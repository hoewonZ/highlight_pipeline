"""Local raw-video evidence and native timeline entry point."""
import argparse, hashlib, json, math, os, subprocess, sys, tempfile
from pathlib import Path
from fractions import Fraction

SKILL = Path(__file__).resolve().parents[1]

def read(p):
    return json.loads(Path(p).read_text(encoding="utf-8-sig"))

def write(p, obj):
    p = Path(p)
    text = obj if isinstance(obj, str) else json.dumps(obj, ensure_ascii=False, indent=1, allow_nan=False)
    with tempfile.NamedTemporaryFile("w", dir=p.parent, delete=False, encoding="utf8") as f:
        f.write(text)
    os.replace(f.name, p)

def digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False).encode()).hexdigest()

def require(ok, reason):
    if not ok:
        raise ValueError(reason)

def setup():
    local = SKILL / "local.json"
    default = read(local).get("repo") if local.exists() else None
    paths = [os.getenv("HIGHLIGHT_ROOT"), Path.cwd(), default]
    repo = next((Path(x).resolve() for x in paths if x and (Path(x)/"pipeline/preview.py").is_file()), None)
    require(repo, "请设置 HIGHLIGHT_ROOT 为 highlight_pipeline 根目录")
    env = repo / ".venv-gpu"
    py = env / ("Scripts/python.exe" if os.name=="nt" else "bin/python")
    if py.exists() and Path(sys.prefix).resolve()!=env.resolve() and not os.getenv("DIRECT_VIDEO_PYTHON"):
        sys.exit(subprocess.call([str(py), "-X", "utf8", "-B", str(Path(__file__).resolve()), *sys.argv[1:]],
                                 env=dict(os.environ, DIRECT_VIDEO_PYTHON="1")))
    sys.path.insert(0, str(repo))
    settings = repo / os.getenv("HIGHLIGHT_SETTINGS_FILE", ".gui_settings.json")
    cfg = read(settings) if settings.is_file() else {}
    from pipeline.gpu import register_cuda_dlls
    register_cuda_dlls()
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    return repo, cfg

def source(v):
    s=v.stat()
    return dict(video=str(v.resolve()), bytes=s.st_size, mtime_ns=s.st_mtime_ns)

def probe(v):
    info=json.loads(subprocess.check_output(["ffprobe","-v","error","-show_streams","-show_format","-of","json",str(v)]))
    vs=next(s for s in info["streams"] if s["codec_type"]=="video" and not s.get("disposition",{}).get("attached_pic"))
    audio=[dict(number=j+1,index=s["index"],codec=s["codec_name"],channels=s.get("channels"),
                title=s.get("tags",{}).get("title","")) for j,s in enumerate(x for x in info["streams"] if x["codec_type"]=="audio")]
    dur=float(info["format"].get("duration") or 0)
    fps=vs.get("avg_frame_rate","0/0")
    return dict(**source(v),video_index=vs["index"],width=vs["width"],height=vs["height"],
                fps=float(Fraction(fps if fps not in ("0/0","0/1") else vs["r_frame_rate"])),
                duration=dur, audio=audio)

def cmd(*args):
    return subprocess.run(["ffmpeg","-hide_banner","-nostdin","-loglevel","error",*map(str,args)],check=True,
                          stdout=subprocess.PIPE).stdout

def frame(v, index, t, width=0):
    args=["-ss",f"{t:.6f}","-i",v,"-map",f"0:{index}","-frames:v",1]
    if width: args+=["-vf",f"scale={width}:-2"]
    return cmd(*args,"-c:v","mjpeg","-q:v",2,"-f","image2pipe","-")

def stamp(t):
    ms=round(t*1000)
    return f"{ms//3600000:02}:{ms//60000%60:02}:{ms//1000%60:02}.{ms%1000:03}"

def sheets(folder, entries, columns=5, count=40):
    from PIL import Image,ImageDraw
    for offset in range(0,len(entries),count):
        rows=entries[offset:offset+count]
        page=Image.new("RGB",(columns*280,math.ceil(len(rows)/columns)*184),"#0d1720")
        draw=ImageDraw.Draw(page)
        for j,(t,f) in enumerate(rows):
            x,y=(j%columns)*280,(j//columns)*184
            with Image.open(folder/f) as im:
                im.thumbnail((278,158))
                page.paste(im,(x,y))
            draw.text((x+4,y+160),f"{stamp(t)}  {t:.3f}s",fill="#83fbd3")
        page.save(folder/f"page-{offset//count+1:03}.jpg",quality=88)

def evidence(job,meta):
    import re, wave
    v=Path(meta["video"])
    streams=meta["tracks"]
    folder=job/"frames"
    folder.mkdir(exist_ok=True)
    args=["ffmpeg","-hide_banner","-nostdin","-y","-loglevel","info","-skip_frame","nokey","-i",str(v),
          "-map",f"0:{meta['video_index']}","-vf","showinfo,scale=480:-2","-fps_mode","passthrough",
          "-q:v","4",str(folder/"k%07d.jpg")]
    for key,n in streams.items():
        args+=["-map","0:"+str(meta["audio"][n-1]["index"]),"-af","aresample=16000:async=1:first_pts=0",
               "-ar","16000","-ac","1",str(job/(key+".wav"))]
    with (job/"decode.log").open("wb") as log:
        ret=subprocess.run(args,stderr=log)
    logs=(job/"decode.log").read_text(encoding="utf8",errors="replace")
    times=[float(t) for t in re.findall(r"pts_time:\s*([0-9.e+-]+)",logs)]
    require(ret.returncode==0 and times,"解码未完成，检查 decode.log")
    entries=[(t,f"k{j:07d}.jpg") for j,t in enumerate(times,1)]
    require(all((folder/f).exists() for _,f in entries),"关键帧与时间戳不一致")
    lengths={}
    for key in streams:
        with wave.open(str(job/(key+".wav"))) as w:
            lengths[key]=w.getnframes()/16000
    cut="ended prematurely" in logs.lower()
    duration=meta["duration"]
    if cut or not duration:
        duration=max(max(lengths.values()),times[-1]+1/meta["fps"])
        meta["warning"]="容器时长缺失或提前中断，按可解码音频和末帧估时，末尾须定点核验"
    meta.update(duration=duration,decoded_audio=lengths,last_keyframe=times[-1],n_frames=len(entries))
    write(job/"frames.json",entries)
    # Retain all keyframe timestamps, limit the first inspection pass.
    subset=[entries[0]]
    for x in entries[1:]:
        if x[0]-subset[-1][0]>=max(2,duration/120):subset.append(x)
    if subset[-1]!=entries[-1]:subset.append(entries[-1])
    sheets(folder,subset)
    write(job/"media.json",meta)

def look(job,m,a):
    times=list(a.at or [])
    if a.window:
        lo,hi,step=a.window
        require(0<=lo<hi<=m["duration"] and step>0,"窗口需为起点、终点、采样间隔（秒）")
        times.extend(lo+j*step for j in range(math.ceil((hi-lo)/step)))
    require(times and all(0<=x<m["duration"] for x in times),"需提供有效的 --at 或 --window")
    folder=job/("review-"+digest(times)[:10])
    folder.mkdir(exist_ok=True)
    entries=[]
    for j,t in enumerate(times):
        f=f"at-{t:.4f}.jpg"
        if not (folder/f).exists():
            im=frame(m["video"],m["video_index"],t)
            require(im,f"{t} 秒无可读画面")
            (folder/f).write_bytes(im)
        entries.append([t,f])
    sheets(folder,entries,4,24)
    write(folder/"index.json",entries)
    print(folder)

def load_job(job):
    m=read(job/"media.json")
    require(all(m[k]==v for k,v in source(Path(m["video"])).items()),"原片已变化，请建新任务")
    return m

def plan(job,m):
    p=read(job/"plan.json")
    require(p["source"]==m["id"],"方案与录像不匹配")
    require(isinstance(p["events"],list) and p["events"],"先阅读证据并填写事件")
    require(p["name"].strip() and p["summary"].strip(),"填写预览名和剪辑思路")
    ids=set()
    for e in p["events"]:
        require(e["id"] not in ids and e["title"].strip() and e["observation"].strip(),"事件 ID 重复或缺少观察")
        ids.add(e["id"])
        require(0<=e["start"]<e["end"]<=m["duration"] and e["refs"],"检查事件区间和证据")
        for ref in e["refs"]:
            path=(job/ref.split("#")[0]).resolve()
            require(path.is_relative_to(job) and path.is_file(),f"证据不存在 {ref}")
    last=0
    for c in p["cuts"]:
        require(last<=c["start"]<c["end"]<=m["duration"] and c["event"] in ids and c["why"].strip(),
                "选段必须按原片排序、不重叠且引用本片事件")
        require(any(c["event"]==e["id"] and e["start"]<c["end"] and c["start"]<e["end"] for e in p["events"]),"选段与事件无交集")
        last=c["end"]
    require(p["cuts"],"缺少选段")
    return p

def main():
    ap=argparse.ArgumentParser(description=__doc__)
    sub=ap.add_subparsers(dest="action",required=True)
    sub.add_parser("probe").add_argument("video",type=Path,nargs="+")
    s=sub.add_parser("scan")
    s.add_argument("video",type=Path)
    s.add_argument("--job",type=Path,required=True)
    for key in ["mic","game","mix"]:s.add_argument("--"+key,type=int,required=key=="mic")
    s.add_argument("--language",default="zh")
    s.add_argument("--model",default="small")
    s.add_argument("--device",choices=["auto","cuda","cpu"],default="auto")
    for key in ["look","listen","detail","build","check"]:
        q=sub.add_parser(key);q.add_argument("job",type=Path)
        if key=="listen":
            q.add_argument("--track",choices=["mic","game","mix"],default="mic")
            q.add_argument("--window",type=float,nargs=2,required=True)
        if key=="look":
            q.add_argument("--at",type=float,nargs="+")
            q.add_argument("--window",type=float,nargs=3)
        if key=="detail":
            q.add_argument("--reference",type=Path)
            q.add_argument("--no-ast",action="store_true")
            q.add_argument("--device",choices=["auto","cuda","cpu"],default="auto")
        if key=="build":
            q.add_argument("--out",type=Path)
        if key=="check":q.add_argument("--api",action="store_true")
    a=ap.parse_args()
    if a.action=="probe":
        for v in a.video:print(json.dumps(probe(v),ensure_ascii=False))
        return
    repo,cfg=setup()
    job=a.job.resolve()
    if a.action=="check":
        from project import check
        check(job,a.api,repo)
        return
    if a.action=="scan":
        meta=probe(a.video)
        tracks={k:getattr(a,k) for k in ("mic","game","mix") if getattr(a,k)!=None}
        require(all(1<=j<=len(meta["audio"]) for j in tracks.values()),"音轨按音频流从 1 开始编号")
        require(len(set(tracks.values()))==len(tracks),"混音单轨请仅指定 --mic 并把内容标为混合待核")
        identity=digest([meta,tracks,a.language,a.model])
        job.mkdir(parents=True,exist_ok=True)
        if any(job.iterdir()):
            require((job/"identity").exists() and (job/"identity").read_text()==identity,"目录非空或输入变化，请换工作目录")
        write(job/"identity",identity)
        if not (job/"media.json").exists():
            meta.update(id=identity,tracks=tracks,language=a.language,model=a.model)
            evidence(job,meta)
        m=load_job(job)
        from sound import scan
        scan(job,m,repo,cfg,a)
        if not (job/"plan.json").exists():
            write(job/"plan.json",dict(source=identity,name=a.video.stem,summary="",players=[],events=[],cuts=[]))
        print(job,m.get("warning",""))
        return
    m=load_job(job)
    if a.action=="look":return look(job,m,a)
    if a.action=="listen":
        import wave
        lo,hi=a.window
        require(a.track in m["tracks"] and 0<=lo<hi<=m["duration"],"音轨或时间范围错误")
        out=job/f"listen-{a.track}-{lo}-{hi}.wav"
        with wave.open(str(job/(a.track+".wav"))) as f:
            f.setpos(round(lo*16000))
            buf=f.readframes(round((hi-lo)*16000))
            require(buf,"无可读音频")
            with wave.open(str(out),"wb") as dest:
                dest.setparams(f.getparams())
                dest.writeframes(buf)
        print(out)
        return
    p=plan(job,m)
    if a.action=="detail":
        from sound import detail
        detail(job,m,repo,cfg,p,a)
    else:
        from project import build
        build(job,m,repo,cfg,p,a)

if __name__=="__main__":
    sys.modules["direct"]=sys.modules[__name__]
    main()
