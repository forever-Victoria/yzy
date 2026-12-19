"""按 B01 人工标注口径，为所有正式组生成自动事件表。"""
from __future__ import annotations
import csv,json,math
from pathlib import Path
import numpy as np
from scipy.ndimage import gaussian_filter1d

ROOT=Path(__file__).resolve().parents[1]; DATA=ROOT/'data'/'formal'; HERE=Path(__file__).resolve().parent; RESULTS=HERE/'results'; OUT=HERE/'manual_events_all.csv'
def analysis_dir(block): return RESULTS / block.name

def read(p):
 with p.open(encoding='utf-8-sig',newline='') as f:return list(csv.DictReader(f))
def write(p,rows,fields):
 with p.open('w',encoding='utf-8-sig',newline='') as f:
  w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(rows)
def f(x):
 try:return float(x)
 except:return np.nan

def pose_signal(rows):
 t=np.array([f(r['video_s']) for r in rows]); ok=np.array([r.get('pose_detected')=='1' for r in rows])
 cols=['hip_center_y','left_ankle_y','right_ankle_y','left_foot_y','right_foot_y','trunk_angle_deg']
 vals={}
 for c in cols:
  a=np.array([f(r.get(c,'')) for r in rows]); good=np.isfinite(a)&ok
  if good.sum()<10: a=np.full(len(rows),np.nan)
  else:a=np.interp(t,t[good],a[good])
  vals[c]=a
 hip=gaussian_filter1d(vals['hip_center_y'],1)
 foot=np.nanmean(np.vstack([vals['left_foot_y'],vals['right_foot_y']]),axis=0)
 angle=gaussian_filter1d(vals['trunk_angle_deg'],1)
 vel=lambda a: np.abs(np.gradient(a,t))
 signal=vel(hip)*2+vel(foot)+vel(angle)*.03
 return t,vals,gaussian_filter1d(np.nan_to_num(signal),2),ok

def nearest(t,x): return int(np.argmin(np.abs(t-x)))
def choose_takeoff(t,s,lo,hi):
 ix=np.where((t>=lo)&(t<=hi))[0]
 if not len(ix): return None,0
 # strongest transition after jump cue; avoid the first 0.25 seconds of prompt reaction.
 k=ix[np.argmax(s[ix])]; score=float(s[k]/(np.median(s[ix])+1e-9)); return k,min(1,score/4)
def choose_landing(t,vals,take,hi):
 ix=np.where((t>=t[take]+.12)&(t<=hi))[0]
 if not len(ix):return None,0
 # landing is the first strong downward-to-upward body transition; use largest positive hip velocity.
 hip=vals['hip_center_y']; d=np.gradient(hip,t); k=ix[np.argmax(d[ix])]
 return k,.75
def stable(t,s,landing,release):
 start=t[landing]+.4; end=min(t[landing]+4,release-0.2)
 ix=np.where((t>=start)&(t<=end))[0]
 if not len(ix):return landing,.35
 base=np.median(s[max(0,landing-5):landing+5]); threshold=max(base*1.15,np.quantile(s[ix],.35))
 win=max(3,int(round(1/(np.median(np.diff(t))*1.0))))
 for k in ix:
  j=np.searchsorted(t,t[k]+1)
  if j<=k or j>len(s):continue
  if np.nanmedian(s[k:j])<=threshold:return k,.7
 return ix[0],.4

def process_block(block):
 q=json.loads((analysis_dir(block)/'quality.json').read_text(encoding='utf-8'))
 sync=q['views']['正面']['sync']; rows=read(analysis_dir(block)/'pose_正面.csv'); t,vals,s,ok=pose_signal(rows)
 ev=read(block/'events.csv'); trials=read(block/'trials.csv')
 by={}
 for r in ev:
  if r['trial_id']:by.setdefault(r['trial_id'],{})[r['event_type']]=float(r['elapsed_s'])
 out=[]
 for tr in trials:
  tid=tr['trial_id']; cue=by.get(tid,{}).get('jump_cue'); rel=by.get(tid,{}).get('release_cue')
  if cue is None:continue
  vcue=(cue-sync['imu_intercept_s'])/sync['imu_s_per_video_s']; vrel=(rel-sync['imu_intercept_s'])/sync['imu_s_per_video_s'] if rel is not None else min(t[-1],vcue+7)
  tk,tc=choose_takeoff(t,s,vcue+.25,min(vcue+3.5,t[-1]))
  if tk is None:continue
  lk,lc=choose_landing(t,vals,tk,min(tk and t[tk]+1.8,t[-1]))
  if lk is None:lk=min(tk+1,len(t)-1);lc=.25
  st,sc=stable(t,s,lk,vrel)
  # B01 rule: release is operator cue plus the observed human reaction delay, capped by trial end.
  release_time=min(max(vrel+1.3,t[st]+1),t[-1])
  relk=nearest(t,release_time)
  has_comp='compensatory_step' in (tr.get('outcomes') or '')
  if has_comp:
   ix=np.where((t>=t[lk])&(t<=t[st]))[0]; ck=int(ix[np.argmax(s[ix])]) if len(ix) else None; cc=.45
  else: ck=None;cc=1.0
  def row(kind,k,conf,note=''):
   return {'block_id':tr['block_id'],'trial_id':tid,'event_type':kind,'frame':int(rows[k]['frame']) if k is not None else 'none','video_s':f'{t[k]:.6f}' if k is not None else 'none','confidence':f'auto_{conf:.2f}','note':note,'view':'正面','source':'automatic'}
  out += [row('takeoff',tk,tc,'动作强度峰值窗口自动识别'),row('landing',lk,lc,'髋部向下回落转折自动识别')]
  out += [row('compensatory_step',ck,cc,'trial outcomes 标记补偿落脚；请抽查视频' if ck is not None else '未在 trials outcomes 中标记补偿落脚')]
  out += [row('stable_start',st,sc,'连续低运动约 1 秒的起点')]
  out += [row('release',relk,.55,'release cue 后按 B01 反应延迟估计；建议抽查')]
 return out

allrows=[]
for block in sorted(DATA.glob('S*/*_B*')):
 try:allrows.extend(process_block(block))
 except Exception as e: print('ERROR',block.name,e)
fields=['block_id','trial_id','event_type','frame','video_s','confidence','note','view','source']
# 用户人工 B01 标注优先，不能被再次运行的自动输出覆盖。
from member2 import load_manual, normalize_events
manual=[]
for r in normalize_events(load_manual()):
 manual.append({'block_id':r['block_id'],'trial_id':r['trial_id'],'event_type':r['event_type'],
                'frame':r['frame_int'] or 'none','video_s':r['frame_video_s'] or 'none',
                'confidence':r['confidence'] or 'manual_clear','note':r['event_note'],
                'view':'正面','source':'manual'})
allrows=[r for r in allrows if r['block_id'] not in {m['block_id'] for m in manual}]+manual
order={'takeoff':0,'landing':1,'compensatory_step':2,'stable_start':3,'release':4}
allrows.sort(key=lambda r:(r['block_id'],r['trial_id'],order.get(r['event_type'],99)))
write(OUT,allrows,fields)
print('rows',len(allrows),'trials',len({r['trial_id'] for r in allrows}),'out',OUT)
