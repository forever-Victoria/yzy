"""成员二统一处理入口：姿态、IMU、自动同步和人工事件接入。"""
from __future__ import annotations
import csv, json, math, zipfile, argparse
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / 'data' / 'formal'
HERE = Path(__file__).resolve().parent
MANUAL = HERE / 'manual_events.xlsx'
RESULTS = HERE / 'results'

def analysis_dir(block):
    return RESULTS / block.name


def read_csv(p):
    with p.open(encoding='utf-8-sig', newline='') as f: return list(csv.DictReader(f))

def write_csv(p, rows, fields):
    with p.open('w', encoding='utf-8-sig', newline='') as f:
        w=csv.DictWriter(f,fieldnames=fields,extrasaction='ignore'); w.writeheader(); w.writerows(rows)

def xlsx_rows(path):
    """读取本任务单表 xlsx，避免要求用户额外安装 Excel Python 包。"""
    ns='{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
    with zipfile.ZipFile(path) as z:
        strings=[]
        if 'xl/sharedStrings.xml' in z.namelist():
            root=ET.fromstring(z.read('xl/sharedStrings.xml'))
            for si in root.findall(ns+'si'):
                strings.append(''.join(t.text or '' for t in si.iter(ns+'t')))
        root=ET.fromstring(z.read('xl/worksheets/sheet1.xml'))
        table=[]
        for row in root.findall('.//'+ns+'row'):
            vals={}
            for cell in row.findall(ns+'c'):
                ref=cell.attrib['r']; col=''.join(c for c in ref if c.isalpha())
                v=cell.find(ns+'v'); value='' if v is None else v.text
                if cell.attrib.get('t')=='s' and value!='': value=strings[int(value)]
                vals[col]=value
            table.append([vals.get(chr(ord('A')+i),'') for i in range(7)])
    return table

def excel_msf_seconds(value, fps=30.0):
    """Excel 时间单元格按 用户约定的 分:秒:帧 解释，而不是时:分:秒。"""
    try:
        total=float(value)*86400.0
        hours=int(total//3600); minutes=int((total%3600)//60); seconds=int(total%60)
        return hours*60.0 + minutes + seconds/fps
    except (TypeError,ValueError): return None

def load_manual():
    rows=xlsx_rows(MANUAL)
    headers=rows[0]; out=[]
    for raw in rows[1:]:
        r=dict(zip(headers,raw));
        if not r.get('block_id'): continue
        frame=r.get('frame','')
        if str(frame).strip().lower() in {'none',''}:
            r['frame']=''; r['frame_int']=''; r['manual_video_s']=''
        else:
            r['frame_int']=str(int(float(frame)))
        r['manual_time_excel_s']=excel_msf_seconds(r.get('video_s')) if r.get('video_s') not in {'','none'} else ''
        out.append(r)
    return out

def video_fps(block, view='正面'):
    # quality.json already records the decoded stream rate.
    q=json.loads((analysis_dir(block)/'quality.json').read_text(encoding='utf-8'))
    return float(q['views'][view]['fps_nominal'])

def normalize_events(events):
    by_block={}
    for e in events: by_block.setdefault(e['block_id'],[]).append(e)
    result=[]
    for block_id, items in by_block.items():
        block=DATA / block_id[:3] / block_id
        if not block.exists():
            # current layout is formal/S01/S01_B01
            block=DATA/'S01'/block_id
        fps=video_fps(block,'正面')
        for e in items:
            e=dict(e); e['fps_nominal']=f'{fps:.6f}'
            e['video_s']=f'{float(e["manual_time_excel_s"]):.6f}' if e.get('manual_time_excel_s') not in {'',None} else ''
            e['frame_video_s']=f'{int(e["frame_int"])/fps:.6f}' if e.get('frame_int') else ''
            e['event_note']=e.get('note') or ''
            e['manual_time_error_s']=(f'{float(e["manual_time_excel_s"])-float(e["frame_video_s"]):.6f}'
                                      if e.get('manual_time_excel_s') not in {'',None} and e.get('frame_video_s') else '')
            # exact mapping is taken from the corresponding view's quality parameters.
            q=json.loads((analysis_dir(block)/'quality.json').read_text(encoding='utf-8'))
            sync=q['views']['正面']['sync']
            e['aligned_imu_elapsed_s']=(f'{float(sync["imu_intercept_s"])+float(sync["imu_s_per_video_s"])*float(e["video_s"]):.6f}'
                                        if e.get('video_s') and sync.get('reliable') else '')
            result.append(e)
    return result

def main():
    parser=argparse.ArgumentParser(description="成员二统一入口")
    parser.add_argument("--process", action="store_true", help="重新处理所有正式组视频和 IMU")
    parser.add_argument("--ffmpeg", default="ffmpeg", help="ffmpeg 路径，用于双视频音频同步")
    args=parser.parse_args()
    if args.process:
        import sys
        sys.path.insert(0, str(HERE))
        from pipeline import run
        for block in sorted(DATA.glob("S*/*_B*")):
            if (block / "video").exists():
                run(block, analysis_dir(block), 6, None, args.ffmpeg)
    events=normalize_events(load_manual())
    fields=['block_id','trial_id','event_type','frame_int','video_s','frame_video_s','aligned_imu_elapsed_s','confidence','event_note','manual_time_excel_s','manual_time_error_s','fps_nominal']
    write_csv(HERE/'member2_events.csv',events,fields)
    summary=[]
    for block in sorted(DATA.glob('S*/*_B*')):
        p=analysis_dir(block)/'quality.json'
        if not p.exists(): continue
        q=json.loads(p.read_text(encoding='utf-8'))
        ev=[e for e in events if e['block_id']==q['block_id']]
        summary.append({'block_id':q['block_id'],'videos':len(q['views']),
                        'sync_reliable':sum(bool(v['sync'].get('reliable')) for v in q['views'].values()),
                        'manual_event_rows':len(ev),'manual_trials':len({e['trial_id'] for e in ev}),
                        'min_pose_detection_rate':round(min(v['pose_detected_frames']/v['sampled_frames'] for v in q['views'].values()),3),
                        'max_imu_gap_s':q['imu']['max_receive_gap_s']})
    write_csv(HERE/'member2_summary.csv',summary,list(summary[0]) if summary else ['block_id'])
    print(json.dumps({'manual_events':len(events),'blocks':len(summary),'summary':summary},ensure_ascii=False,indent=2))

if __name__=='__main__': main()
