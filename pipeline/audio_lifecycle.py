"""Retain validated analysis tracks; release upstream files only after phase 3 commits."""
import copy
import json
import os
import shutil
from pathlib import Path
from pipeline.audio_cache import file_identity, audio_info, ANALYSIS_PCM_VERSION
from pipeline.common import write_json


def paths(value):
    return list(value) if isinstance(value, (tuple, list)) else [value]


def provenance(cfg, p3):
    from pipeline.echo_cancel import preprocessing_signature
    return dict(version=1, source=file_identity(cfg['video']),
                preprocessing=preprocessing_signature({'phase3': p3}),
                demucs={k:p3['demucs'][k] for k in ('model','two_stems')})


def marker(cfg):
    return Path(cfg['tmp_dir'])/'retained_audio.json'


def _managed(path, root):
    path=Path(path).absolute();root=Path(root).resolve()
    if path.suffix.lower()!='.wav' or path.is_symlink() or not path.resolve().is_relative_to(root):
        raise ValueError('音频路径不属于本任务缓存目录: '+str(path))
    return path


def load_tracks(cfg, p3):
    try:
        record=json.loads(marker(cfg).read_text(encoding='utf8'))
        if not isinstance(record,dict) or record.get('key')!=provenance(cfg,p3):return None
        if not isinstance(record.get('upstream'),list) or not isinstance(record.get('superseded',[]),list):return None
        for row in record['upstream']+record.get('superseded',[]):
            if not isinstance(row,dict) or not isinstance(row.get('path'),str) or type(row.get('size')) is not int or type(row.get('mtime_ns')) is not int:return None
        for role in ('voice','game'):
            entries=record['outputs'][role]
            if not isinstance(entries,list) or not entries:return None
            is_list=record['lists'][role]
            if type(is_list) is not bool or (not is_list and len(entries)!=1):return None
            for entry in entries:
                path=Path(entry['identity']['path'])
                if file_identity(path)!=entry['identity'] or audio_info(path)!=entry['audio']:return None
        if record.get('aec_report') and not isinstance(record['aec_report'],dict):return None
        if record.get('aec_report'):cfg['_aec_report']=copy.deepcopy(record['aec_report'])
        return record
    except (OSError,ValueError,KeyError,TypeError,AttributeError,RuntimeError):return None


def track_values(record):
    return tuple([e['identity']['path'] for e in record['outputs'][role]]
                 if record['lists'][role] else record['outputs'][role][0]['identity']['path']
                 for role in ('voice','game'))


def matches_outputs(manifest,key,outputs,*,duration,sr,channels):
    """Validate only required roles, allowing migration from an older pair marker."""
    try:
        record=json.loads(Path(manifest).read_text(encoding='utf8'))
        if not isinstance(record,dict) or record.get('version')!=1 or record.get('key')!=key:return False
        registered={row['path']:row for row in record['outputs']}
        for output in outputs:
            current=file_identity(output);info=audio_info(output)
            if (registered.get(current['path'])!=current or abs(info['duration']-duration)>1
                    or info['sr']!=sr or info['channels']!=channels):return False
        return bool(outputs)
    except (OSError,ValueError,KeyError,TypeError,RuntimeError):return False


def remove_files(files, root, protected=()):
    """Delete exact managed files only; redirects and concurrent changes are rejected."""
    protected={os.path.normcase(str(Path(p).resolve())) for p in protected}
    removed=[]
    for item in files:
        try:
            identity=item if isinstance(item,dict) else file_identity(item)
            path=_managed(identity['path'],root)
            if os.path.normcase(str(path.resolve())) in protected:continue
            if file_identity(path)!=identity:continue
            path.unlink();removed.append(identity)
        except FileNotFoundError:pass
        except (OSError,ValueError) as error:
            print(f'[p3-cleanup] 保留未能安全清理的文件：{item}；{error}',flush=True)
    return removed


def record_tracks(cfg,p3,voice,game,upstream):
    # All final files must exist before publishing a reusable marker.
    if not all(Path(p).is_file() for value in (voice,game) for p in paths(value)):return None
    outputs={role:[dict(identity=file_identity(p),audio=audio_info(p))
                   for p in paths(value)] for role,value in [('voice',voice),('game',game)]}
    protected={e['identity']['path'] for entries in outputs.values() for e in entries}
    cleanup=[]
    for path in upstream:
        if path and Path(path).is_file():
            try:managed=_managed(path,cfg['tmp_dir'])
            except ValueError:continue  # Read redirected audio, but never delete outside this task.
            if os.path.normcase(str(managed.resolve())) not in protected:cleanup.append(file_identity(managed))
    superseded=[]
    try:
        previous=json.loads(marker(cfg).read_text(encoding='utf8'))
        superseded=previous.get('superseded',[])+previous.get('upstream',[])
        superseded += [e['identity'] for entries in previous.get('outputs',{}).values() for e in entries]
    except (OSError,ValueError,KeyError,TypeError,AttributeError):pass
    superseded=[r for r in superseded if isinstance(r,dict) and r.get('path') not in protected]
    record=dict(key=provenance(cfg,p3),outputs=outputs,superseded=superseded,
                lists=dict(voice=isinstance(voice,(list,tuple)),game=isinstance(game,(list,tuple))),
                upstream=cleanup,aec_report=copy.deepcopy(cfg.get('_aec_report',{})))
    write_json(marker(cfg),record)
    if load_tracks(cfg,p3) is None:raise RuntimeError('最终分析音轨保存验证失败，未清理上游缓存')
    return record


def adopt_legacy_tracks(cfg,p3):
    """Read-only provenance checks let completed older tasks release redundant WAVs.

    Never run extraction, AEC or a model merely to clean an already completed task.
    The retained-track marker commits before any old input can be released.
    """
    import hashlib
    import soundfile as sf
    from pipeline.audio_cache import cache_matches
    from pipeline.echo_cancel import VERSION
    from pipeline.phase3 import _track_index, _WAV_SAFE_BYTES
    raw=Path(cfg['tmp']['raw']);sep=Path(cfg['tmp']['sep']);upstream=[]
    try:
        def original(role,index):
            path=raw/(f'{role}_16k_mono.wav' if role.startswith('track') else f'{role}_{index}_16k_mono.wav')
            key=dict(source=file_identity(cfg['video']),track=index,sr=p3['sr'],channels=1,codec='pcm_s16le',version=ANALYSIS_PCM_VERSION)
            if not cache_matches(str(path)+'.cache.json',key,[path],duration=audio_info(path)['duration'],sr=p3['sr'],channels=1):
                raise ValueError('旧抽轨缺少可验证的来源')
            upstream.append(str(path));return str(path)
        if p3['audio']['mixed']:
            index=_track_index(p3['audio']['source_track']);source=original('track'+str(index),index)
            # Mixed-mode extraction uses trackN_16k_mono.wav, without a second index.
            tag='track'+str(index);game=None
        else:
            gi=_track_index(p3['audio']['game_track']);vi=_track_index(p3['audio']['voice_track'])
            game=original('game',gi);source=original('voice',vi);tag='voice'+str(vi)
            if p3.get('aec',{}).get('enabled'):
                inputs=[]
                for path in (source,game):
                    info=Path(path).stat();inputs.append(dict(path=str(Path(path).resolve()),size=info.st_size,mtime_ns=info.st_mtime_ns))
                key=hashlib.sha256(json.dumps(dict(version=VERSION,inputs=inputs,settings=p3['aec']),sort_keys=True).encode()).hexdigest()
                aec=Path(cfg['tmp']['aec'])/('voice_aec_'+key[:16]+'.wav')
                report=json.loads(aec.with_suffix('.json').read_text(encoding='utf8'))
                with sf.SoundFile(aec) as audio:
                    if report['signature']!=key or audio.frames!=report['output_samples'] or audio.samplerate!=16000 or audio.channels!=1:
                        raise ValueError('旧 AEC 结果不完整')
                audio_info(aec);cfg['_aec_report']=report;source=str(aec);upstream.append(source)
                if report['applied_blocks']:tag+='_aec_'+key[:12]
        redundant=[]
        def stems(src,directory,name,keep_background):
            inp=directory/(name+'_44k_stereo.wav');base=directory/p3['demucs']['model']/inp.stem
            required=[str(base/'vocals.wav')]+([str(base/'no_vocals.wav')] if keep_background else [])
            key=dict(source=file_identity(src),model=p3['demucs']['model'],two_stems='vocals',version=1)
            if not matches_outputs(str(inp)+'.demucs.cache.json',key,required,duration=audio_info(src)['duration'],sr=44100,channels=2):
                raise ValueError('旧分离结果缺少可验证的完整输出')
            redundant.append(str(inp))
            if not keep_background:redundant.append(str(base/'no_vocals.wav'))
            return required
        voice=source
        if p3['audio']['mixed'] or p3['voice'].get('separate',True):
            keep=p3['audio']['mixed'];info=sf.info(source)
            if info.duration*44100*4>_WAV_SAFE_BYTES:
                folder=sep/(tag+'_parts');seconds=_WAV_SAFE_BYTES//max(44100*4,info.samplerate*info.channels*2)
                per=max(1,seconds)*info.samplerate;voices=[];backgrounds=[]
                for index,start in enumerate(range(0,info.frames,per),1):
                    part=folder/f'source_{index:04d}.wav';count=min(per,info.frames-start)
                    key=dict(source=file_identity(source),start_frame=start,frames=count,version=1)
                    if not cache_matches(str(part)+'.cache.json',key,[part],duration=count/info.samplerate,sr=info.samplerate,channels=info.channels):
                        raise ValueError('旧容量分段不完整')
                    outputs=stems(part,folder,f'part{index:04d}',keep);voices.append(outputs[0]);upstream.append(str(part))
                    if keep:backgrounds.append(outputs[1])
                voice=voices
                if keep:game=backgrounds
            else:
                outputs=stems(source,sep,tag,keep);voice=outputs[0]
                if keep:game=outputs[1]
        return record_tracks(cfg,p3,voice,game,upstream+redundant)
    except (OSError,ValueError,KeyError,TypeError,RuntimeError):
        return None


def finish_cleanup(cfg,p3):
    from pipeline.preflight import phase_status
    if not cfg.get('tmp_dir'):return []
    if not phase_status(cfg,3)['done']:return []
    record=load_tracks(cfg,p3)
    if record is None:record=adopt_legacy_tracks(cfg,p3)
    if record is None:return []
    protected=[e['identity']['path'] for entries in record['outputs'].values() for e in entries]+[cfg['video']]
    candidates={r['path']:r for r in record.get('superseded',[])+record['upstream']}
    removed=remove_files(candidates.values(),cfg['tmp_dir'],protected)
    if removed:
        print(f"[p3-cleanup] 阶段三结果已验证，清理 {len(removed)} 个上游音频，释放 "
              f"{sum(r['size'] for r in removed)/1024**3:.2f} GiB；保留最终分析音轨及断点",flush=True)
        try:
            write_json(Path(cfg['tmp_dir'])/'audio_cleanup.json',dict(deleted=removed,retained=protected))
        except OSError as error:print('[p3-cleanup] 清理报告写入失败：'+str(error),flush=True)
    return removed


def require_space(directory, required, label):
    path=Path(directory)
    while not path.exists():path=path.parent
    free=shutil.disk_usage(path).free
    margin=min(128*1024**2,max(1024**2,required//20))
    if free<required+margin:
        raise OSError(28,f'{label}需要至少 {required/1024**3:.2f} GiB 输出空间，'
                        f'当前仅余 {free/1024**3:.2f} GiB；已保留成功分块，请释放空间后 reuse',str(directory))
