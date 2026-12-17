from direct import *
import html,shutil,uuid,urllib.request as http
from pipeline.scene_storage import validate_scene_document
from pipeline.dialogue_storage import dialogue_hash,apply_annotations,EMOTIONS
from pipeline.speech_timing import validate_dialogue_timing,needs_timing_review
from pipeline.preview import validate_preview_tracks
from pipeline.content_scoring import score_intervals,preview_projection,validate_scoring

def clip(src,tr,sub,a,b,label,color,tip,**kw):
    return dict(src=src,track=tr,sub=sub,start=a,end=b,label=label,color=color,tip=tip,
                virtual_scene=False,virtual_voice_src='',selected=False,**kw)

def build(job,m,repo,cfg,p,a):
    data=read(job/'detail.json')
    require(data['plan']==digest(p),'方案有变化，请重新 detail')
    edges=data['edges'];rows=data['rows'];video=m['video'];dur=m['duration']
    edits=read(job/'edits.json')
    require(edits['rows_hash']==digest(rows),'请核对新版对白和校订')
    require(set(edits['changes'])<={str(i) for i in range(len(rows))},'校订行号不存在')
    out=a.out.resolve() if a.out else Path(cfg['workspace_root'])/(Path(video).stem+' 直读-'+m['id'][:8])
    require(not out.exists(),'项目已存在，用 --out 另存，避免覆盖')
    out.parent.mkdir(parents=True,exist_ok=True)
    d=Path(tempfile.mkdtemp(dir=out.parent,prefix='.direct-'))
    res=d/'result';res.mkdir()
    aud=d/'tmp/preview_audio';aud.mkdir(parents=True)
    t=m['tracks']
    write(aud/'labels.json',{str(m['audio'][n-1]['index']):dict(mic='玩家语音',game='游戏声',mix='混合试听')[k] for k,n in t.items()})
    players={v['id']:v for v in p['players']}
    require(len(players)==len(p['players']) and all(isinstance(i,int) and i>0 for i in players),'玩家 ID 必须为唯一正整数')
    for v in players.values():v.setdefault('color','#3384a8')
    write(d/'task_settings.json',dict(schema_version=1,video=video,values=dict(extra='',mixed='game' not in t,voice_track=str(t['mic']-1),
          game_track=str(t.get('game',t['mic'])-1),source_track=str(t.get('mix',t['mic'])-1),
          player_voice_count=str(len(players)),player_voice_game=bool(players))))
    events=p['events'];clips=[];scenes=[];anns=[]
    marks=sorted({0,dur,*[v for pair in edges for v in pair]})
    for l,h in zip(marks,marks[1:]):
        keep=[l,h] in edges
        bounds=[l]
        for z in sorted({v for e in events for v in (e['start'],e['end'])}):
            if bounds[-1]+1<z<h-1:bounds.append(round(z*30)/30)
        bounds.append(h)
        for u,v in zip(bounds,bounds[1:]):
            n=math.ceil((v-u)/30)
            grid=[u]+[round(30*(u+(v-u)*k/n))/30 for k in range(1,n)]+[v]
            for lo,hi in zip(grid,grid[1:]):
                def overlap(e):return min(hi,e['end'])-max(lo,e['start'])
                e=max(events,key=overlap)
                if overlap(e)<=0:e={}
                title=e.get('title','动作衔接' if keep else '未细分')
                category=e.get('category','unknown');reason=e.get('observation',title)
                i=len(scenes)+1
                scenes.append(dict(idx=i,start=lo,end=hi,category=category,reason=reason,event_id=e.get('id'),
                              subtype=e.get('subtype','context'),frames=[],frame_times=[],frame_roles=[],planned_frames=0))
                if keep:
                    clips.append(clip('sc'+str(i),'scenes',category,lo,hi,title,'#187e83',reason))
    write(res/'scenes.json',validate_scene_document(dict(video=video,stats=dict(duration_sec=dur,fps=m['fps']),scenes=scenes)))
    for c in p['cuts']:
        anns.append(dict(start=c['start'],end=c['end'],ref=c['event'],reason=c['why'],role=c.get('role','necessary_context'),
                         complete=c.get('complete',True),requires_full_unit=False))
    write(res/'game_sound.json',dict(video=video,analysis_tasks=data['tasks'],zones=data['zones'],coverage=data['coverage'],
          stats=dict(n_tasks=len(data['tasks']),n_zones=len(data['zones']))))
    pending=[];subs=[];notes=[];total=0
    for l,h in edges:
        notes.append(f'{stamp(total)} ← {stamp(l)} – {stamp(h)}')
        total+=h-l
    for i,r in enumerate(rows):
        fix=edits['changes'].get(str(i),{})
        lo,hi=r['start'],r['end']
        pid=fix.get('player_id',r['player_id'])
        require(pid is None or pid in players,'未知玩家 ID')
        who=players.get(pid,dict(name='待分配',color='#64748b'))
        sp='player'+str(pid) if pid else 'player_unknown'
        r.update(speaker=sp,player_id=pid)
        label=fix.get('text',r['text']).strip()
        emo=fix.get('emotion')
        require(emo is None or emo in EMOTIONS,'无效表情')
        offset=0
        for l,h in edges:
            if l<=lo<hi<=h:break
            offset+=h-l
        else:
            pending.append(f'{i} 跨越切点 {label}');continue
        if needs_timing_review(r) or fix.get('drop') or not label:
            pending.append(f"{i} {fix.get('drop','时间待核')} {r['text']}");continue
        x=clip('sp'+str(i),'voice',sp,lo,hi,label,who['color'],who['name']+' · '+label,player_id=pid,
               player_name=who['name'],player_color=who['color'],emotion=emo)
        validate_dialogue_timing(x,r);clips.append(x)
        subs.append((lo-l+offset,hi-l+offset,label))
    sd=dict(video=video,players=list(players.values()),speech=rows,voice_bindings={'player'+str(k):k for k in players},
            stats=dict(n_speech=len(rows),n_player=len(rows),n_npc=0,n_timing_review=len(pending)),scope='预览选段玩家对白')
    sd['dialogue_hash']=dialogue_hash(sd);apply_annotations(sd,sd)
    write(res/'speech.json',sd)
    clips.sort(key=lambda r:(r['start'],r['track']))
    score=score_intervals(edges,scenes,data['zones'],rows,narrative_annotations=anns,dialogue_units=[],
                          voice_sources={c['src'] for c in clips if c['track']=='voice'})
    score.update(clip_projection=preview_projection(clips),status='provisional')
    limit='按抽帧、语音检测和转写分析，可能漏掉短动作、轻声与重叠对白。未逐话题评分。'+data['coverage']+m.get('warning','')
    score['limitations'].append(limit);validate_scoring(score)
    track=dict(id='pv'+uuid.uuid4().hex,name=p['name'],hidden=[],expanded=['scenes','voice'],dialogue_hash=sd['dialogue_hash'],clips=clips,scoring=score)
    pv=dict(schema_version=1,video=video,revision=uuid.uuid4().hex,tracks=[track])
    validate_preview_tracks(pv,rows);write(d/'preview_tracks.json',pv)
    catalog=[]
    for e in events:
        evidence=[]
        for j,ref in enumerate(e['refs']):
            path=ref.split('#')[0]
            dest=(d/'evidence'/path).resolve()
            require(dest.is_relative_to(d/'evidence'),'引用应为相对路径')
            dest.parent.mkdir(parents=True,exist_ok=True)
            if not dest.exists():shutil.copyfile(job/path,dest)
            evidence.append(dict(id=f'R{j}',ref='evidence/'+ref,kind='frame' if path.endswith('.jpg') else 'speech',
                                 observation=e['observation'],start=e['start'],end=e['end'],role='supports'))
        ids=[r['id'] for r in evidence]
        catalog.append(dict(e,type=e.get('type','action'),subtype=e.get('subtype','interaction'),
              occurrence=dict(status=e.get('status','confirmed'),reason=e['observation'],evidence_ids=ids),
              bounds={k:dict(status='estimated',reason='按画面与对白估算') for k in ('start','end')},
              evidence=evidence,claims=e.get('claims',[]),relations=e.get('relations',[]),verification=e.get('verification',[])))
    write(d/'event_catalog.json',dict(schema_version=1,video=video,events=catalog,unlocated_cues=p.get('unlocated_cues',[]),
          coverage=dict(requested=[[0,dur]],gaps=[dict(window=[0,dur],reason=limit)])))
    for filename in ('media.json','plan.json','edits.json','rough.txt','dialogue.txt','detail.json'):
        shutil.copyfile(job/filename,d/filename)
    def time(t):return stamp(t).replace('.',',')
    write(d/'预览全程对白.srt',''.join(f'{j}\n{time(l)} --> {time(h)}\n{s}\n\n' for j,(l,h,s) in enumerate(sorted(subs),1)))
    report='\n'.join([p['name'],video,p['summary'],f'预览 {stamp(total)}，字幕 {len(subs)} 条，未入轨 {len(pending)} 条',
          limit,'','事件',*[f"{e['id']} {stamp(e['start'])} – {stamp(e['end'])} {e['title']}　{e['observation']}" for e in events],
          '','选段原因',*[c['event']+' '+c['why'] for c in p['cuts']],'','预览位置 ← 原片',*notes,'','需核对或排除',*pending])
    write(d/'selection_notes.txt',report)
    write(d/'剪辑报告.html','<!doctype html><meta charset=utf-8><title>剪辑报告</title><pre style="white-space:pre-wrap;max-width:58em;margin:3em auto;font:16px/1.8 sans-serif">'+html.escape(report)+'</pre>')
    check(d,False,repo)
    d.rename(out);print(out)

def check(d,api,repo):
    res=d/'result'
    ss=read(res/'scenes.json');sd=read(res/'speech.json');pv=read(d/'preview_tracks.json')
    validate_scene_document(ss);validate_preview_tracks(pv,sd['speech'])
    video=ss['video'];tr=pv['tracks'][0]
    require(video==sd['video']==pv['video'] and Path(video).is_file(),'源路径异常')
    require(dialogue_hash(sd)==tr['dialogue_hash'],'对白散列不符')
    require(preview_projection(tr['clips'])==tr['scoring']['clip_projection'],'评分引用过期')
    validate_scoring(tr['scoring'])
    lookup={'sc'+str(r['idx']):r for r in ss['scenes']}
    lookup.update({'sp'+str(i):r for i,r in enumerate(sd['speech'])})
    last=total=0
    for c in tr['clips']:
        r=lookup[c['src']];lo,hi=c['start'],c['end']
        require(0<=lo<hi<=ss['stats']['duration_sec'] and (lo,hi)==(r['start'],r['end']),'来源时间异常')
        if c['track']=='scenes':
            require(last<=lo,'场景重叠')
            last=hi;total+=hi-lo
        else:
            validate_dialogue_timing(c,r)
            require(any(l<=lo<hi<=h for l,h in tr['scoring']['intervals']),'对白越界')
    require(abs(total-tr['scoring']['duration'])<1e-5,'时长异常')
    if api:
        proc=subprocess.Popen([sys.executable,'-X','utf8','-m','pipeline.preview','--serve','--dir',str(res),'--video',video,'--port','0'],
                cwd=repo,stdout=subprocess.PIPE,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        try:
            url=proc.stdout.readline().decode().strip()
            require(url.startswith('http://127.0.0.1:'),'预览服务启动失败')
            def get(route,data=None):
                with http.urlopen(http.Request(url+route,data=data),timeout=45) as resp:return json.load(resp)
            require(get('scene-document')['document']['video']==video and get('speech-document')['dialogue_hash']==tr['dialogue_hash'],'回读失败')
            require(get('preview-tracks')['tracks'][0]['id']==tr['id'] and get('event-catalog')['events'] and get('audio-info')['configured'],'未读到轨道、事件或音频')
            require(get('preview-tracks/validate',(d/'preview_tracks.json').read_bytes())['valid'],'项目验证失败')
            with http.urlopen(http.Request(url+'video',headers={'Range':'bytes=0-63'}),timeout=30) as r:require(len(r.read(64))==64,'视频读取失败')
        finally:
            proc.terminate();proc.wait()
    print('OK',stamp(total),len(tr['clips']),'API' if api else 'local')
