import wave,os
import numpy as np
from direct import read,write,require,digest,stamp,cmd,Path

SR=16000
def audio(path):
    with wave.open(str(path)) as f:
        return np.frombuffer(f.readframes(f.getnframes()),dtype='<i2').astype('float32')/32768

def device(a):
    import ctranslate2
    return a.device if a.device!='auto' else ('cuda' if ctranslate2.get_cuda_device_count() else 'cpu')

def asr(job,m,x,segs,name,dev,cfg,tag):
    if not segs:return []
    from pipeline.phase3 import load_asr,transcribe_segments
    folder=Path(cfg.get('model_root',''))/('faster-whisper-'+name)
    model=load_asr(str(folder) if folder.is_dir() else name,dev)
    return transcribe_segments(model,x,SR,segs,.1,m['language'],1 if tag=='rough' else 4,
        str(job),tag,max_chunk=22,pack_gap=1,batch_size=5 if dev=='cuda' else 1,
        checkpoint_key=digest([m['id'],name,segs,tag]))

def listing(rows):
    return ''.join(f"{i} {stamp(r['start'])}-{stamp(r['end'])} {r.get('speaker','')} {r['text']}\n" for i,r in enumerate(rows))

def scan(job,m,repo,cfg,a):
    from faster_whisper.vad import get_speech_timestamps,VadOptions
    if not (job/'levels.json').exists():
        levels={}
        for key in m['tracks']:
            x=audio(job/(key+'.wav'))
            levels[key]=[round(float(10*np.log10(np.mean(x[i:i+SR]**2)+1e-10)),1) for i in range(0,len(x),SR)]
            del x
        write(job/'levels.json',levels)
    if not (job/'rough.json').exists():
        x=audio(job/'mic.wav')
        opt=VadOptions(threshold=.4,min_speech_duration_ms=120,min_silence_duration_ms=250,speech_pad_ms=60,max_speech_duration_s=12)
        vad=[[r['start']/SR,r['end']/SR] for r in get_speech_timestamps(x,opt)]
        write(job/'vad.json',vad)
        rows=asr(job,m,x,vad,m['model'],device(a),cfg,'rough')
        write(job/'rough.json',rows)
    write(job/'rough.txt',listing(read(job/'rough.json')))

def boundaries(p,m,vad,x):
    edges=[]
    for cut in p['cuts']:
        l,h=cut['start'],cut['end']
        if not cut.get('lock'):
            def snap(t,sign):
                ts=t+sign*np.arange(.08,2.01,.04)
                def cost(z):
                    if z<0 or z>=m['duration']:return 1000
                    seg=x[max(0,round((z-.06)*SR)):round((z+.06)*SR)]
                    return (100 if any(a-.06<z<b+.06 for a,b in vad) else 0)+abs(t-z)+min(3,100*float(np.std(seg))) if seg.size else 10
                return float(min(ts,key=cost))
            l,h=snap(l,-1),snap(h,1)
        l=max(0,round(l*30)/30)
        h=min(m['duration'],round(h*30)/30)
        require(round(l*30)<round(h*30),'选段不足一帧')
        if edges and edges[-1][1]>=l:edges[-1][1]=max(edges[-1][1],h)
        else:edges.append([l,h])
    return edges

def identify(ref,players,rows,x,root,dev):
    from pipeline.player_voice import _embeddings
    doc=read(ref/'result/speech.json')
    ordinal=int(read(ref/'task_settings.json')['values']['voice_track'])
    names={r['id']:r['name'] for r in doc['players']}
    parts=[];ids=[]
    for player in players:
        pid=player['id']
        require(names.get(pid)==player['name'],'参考玩家 ID 和姓名不一致')
        samples=[r for r in doc['speech'] if r.get('player_id')==pid and 1.6<r['end']-r['start']<4][:10]
        require(len(samples)>=2,'每位玩家至少需要两条可靠参考句')
        for r in samples:
            y=cmd('-ss',r['start'],'-i',doc['video'],'-t',r['end']-r['start'],'-map',f'0:a:{ordinal}','-ar',SR,'-ac',1,'-f','s16le','-')
            parts.append((len(parts),0,np.frombuffer(y,'<i2').astype('float32')/32768))
            ids.append(pid)
    for i,r in enumerate(rows):
        y=x[round(r['start']*SR):round(r['end']*SR)]
        if len(y)>=SR*.75:parts.append((len(ids)+i,0,y[:4*SR].copy()))
    emb={k:v for k,_,v in _embeddings(parts,str(root/'wavlm-base-plus-sv'),dev)}
    centers={}
    for pid in set(ids):
        z=np.mean([emb[k] for k,n in enumerate(ids) if n==pid],axis=0)
        centers[pid]=z/np.linalg.norm(z)
    for i,r in enumerate(rows,len(ids)):
        if i not in emb:continue
        scores=sorted([(float(emb[i]@c),k) for k,c in centers.items()],reverse=True)
        best,k=scores[0];delta=best-(scores[1][0] if len(scores)>1 else 0)
        r.update(voice_similarity=best,voice_margin=delta)
        if best>=.42 and delta>=.105:r.update(player_id=k,speaker=f'player{k}')

def detail(job,m,repo,cfg,p,a):
    import torch
    torch.set_num_threads(3)
    from pipeline.config import DEFAULTS
    from pipeline.phase3 import ast_classify,assemble_sound_tasks
    dev=device(a);root=Path(cfg.get('model_root',''))
    x=audio(job/'mic.wav');vad=read(job/'vad.json')
    edges=boundaries(p,m,vad,x)
    segs=[[l,h] for l,h in vad if any(l<b and h>u for u,b in edges)]
    rows=asr(job,m,x,segs,p.get('model','medium'),dev,cfg,'detail')
    for r in rows:r.update(player_id=None,speaker='player_unknown',emotion=None)
    if a.reference:
        require(p['players'],'请填写已知玩家')
        identify(a.reference,p['players'],rows,x,root,dev)
    del x
    tasks=[];zones=[];coverage='未进行游戏声分类'
    if 'game' in m['tracks'] and not a.no_ast:
        y=audio(job/'game.wav')
        for l,h in edges:
            while l<min(h,len(y)/SR)-.001:
                b=min(l+3,h,len(y)/SR)
                rms=float(np.sqrt(np.mean(y[round(l*SR):round(b*SR)]**2)))
                tasks.append((l,b,'silence' if rms<.001 else 'unknown',rms));l=b
        if tasks:
            opts=dict(DEFAULTS['phase3']['ast'],model_dir=str(root/'ast'),device=dev,batch_size=6)
            result=ast_classify(y,SR,tasks,opts)
            tasks,zones=assemble_sound_tasks(tasks,result or {})
            coverage='预览区间游戏声 AST' if result else '仅能量检测'
    data=dict(plan=digest(p),edges=edges,rows=rows,tasks=tasks,zones=zones,coverage=coverage)
    write(job/'detail.json',data)
    write(job/'dialogue.txt',listing(rows))
    edits=job/'edits.json'
    if not edits.exists():write(edits,dict(rows_hash=digest(rows),changes={}))
    elif read(edits)['rows_hash']!=digest(rows):
        print('旧校订不匹配，保留旧版，核对后换用 edits-new.json')
        write(job/'edits-new.json',dict(rows_hash=digest(rows),changes={}))
    print(edges,len(rows),coverage)
