"""通过全程动作强度相关性自动估计视频时间到 IMU 接收时间的映射。"""
import csv
import json
import math
from pathlib import Path
import numpy as np
from scipy.ndimage import gaussian_filter1d


def read(path):
    with path.open(encoding='utf-8-sig',newline='') as f:
        return list(csv.DictReader(f))


def motion_video(path, dt=.1):
    rows=read(path)
    t=np.array([float(r['video_s']) for r in rows])
    # 肩髋中心的垂直速度；躯干角速度辅助前倾标记。
    def series(key):
        a=np.array([float(r[key]) if r.get(key) and r.get('pose_detected')=='1' else np.nan for r in rows])
        ok=np.isfinite(a)
        if ok.sum()<20: raise ValueError(f'{path.name}: 有效姿态不足')
        return np.interp(t,t[ok],a[ok])
    hip=gaussian_filter1d(series('hip_center_y'),1)
    ang=gaussian_filter1d(series('trunk_angle_deg'),1)
    speed=np.abs(np.gradient(hip,t))*100 + np.abs(np.gradient(ang,t))*.15
    valid=np.array([r.get('pose_detected')=='1' for r in rows])
    grid=np.arange(0,t[-1],dt)
    signal=np.interp(grid,t,speed)
    mask=np.interp(grid,t,valid.astype(float))>.7
    return grid, signal, mask


def motion_imu(path, dt=.1):
    rows=read(path)
    t=np.array([float(r['imu_elapsed_s']) for r in rows])
    gyro=np.array([float(r['gyro_norm_deg_s']) for r in rows])
    acc=np.array([float(r['acc_norm_g']) for r in rows])
    grid=np.arange(max(0,t[0]),t[-1],dt)
    # 不填补长 BLE 缺口，IMU 不等间隔按接收时刻重采样。
    idx=np.searchsorted(t,grid).clip(1,len(t)-1)
    valid=(t[idx]-t[idx-1]<.5)
    a=np.interp(grid,t,gyro)
    b=np.interp(grid,t,np.abs(acc-1))
    return grid, gaussian_filter1d(a,1)+25*gaussian_filter1d(b,1),valid


def standardize(a):
    a=np.clip(a,0,np.quantile(a,.95))
    return (a-np.mean(a))/(np.std(a)+1e-9)


def estimate(pose_path,imu_path,events_path=None):
    vt,vs,vm=motion_video(pose_path)
    it,ins,im=motion_imu(imu_path)
    vs=standardize(vs);ins=standardize(ins)
    # 视频与 IMU 同一组拍摄；偏移限定为合理的人工开始/结束延迟。
    cue=None
    if events_path and events_path.exists():
        e=read(events_path)
        cue=next((float(r['elapsed_s']) for r in e if r['event_type']=='video_start_confirmed'),None)
    lo=max(-10,(cue-10) if cue is not None else -10)
    hi=min(20,(cue+10) if cue is not None else 20)
    results=[]
    for scale in np.arange(.995,1.0051,.001):
        for offset in np.arange(lo,hi+.001,.1):
            target=offset+scale*vt
            matched=np.interp(target,it,ins,left=np.nan,right=np.nan)
            matchmask=vm & np.isfinite(matched)
            if matchmask.sum()<.3*len(vt): continue
            # 低识别率区域不参与相关性；计算归一化相关系数。
            a=vs[matchmask];b=matched[matchmask]
            score=float(np.corrcoef(a,b)[0,1])
            if math.isfinite(score): results.append((score,float(offset),float(scale)))
    if not results: raise ValueError('没有足够的共同时间覆盖')
    results.sort(reverse=True)
    score,offset,scale=results[0]
    # 误差含运动强度差异，分数是相似性而非真实时间误差。
    return {'method':'motion_envelope_correlation','imu_intercept_s':round(offset,3),
            'imu_s_per_video_s':round(scale,6),'correlation':round(score,4),
            'second_best_outside_1s':round(next((x[0] for x in results if abs(x[1]-offset)>1),0),4),
            'reliable':bool(score>=.35 and score-next((x[0] for x in results if abs(x[1]-offset)>1),0)>=.04),
            'note':'映射至 BLE 通知接收时间；可靠性阈值仅作自动筛查，需用实验样本验证误差'}



def audio_offset(reference_video, other_video, ffmpeg='ffmpeg'):
    """音频包络估计 other 视频相对于 reference 视频的起始时间差。"""
    import subprocess
    from scipy.signal import correlate, correlation_lags
    def envelope(path):
        proc=subprocess.run([ffmpeg,'-v','error','-i',str(path),'-vn','-ac','1','-ar','8000',
                             '-f','f32le','-'],capture_output=True,check=True)
        x=np.frombuffer(proc.stdout,dtype='<f4')
        n=len(x)//800
        if n<50: raise ValueError('视频音轨不足 5 秒')
        x=x[:n*800].reshape(n,800)
        rms=np.sqrt(np.mean(x*x,axis=1)+1e-9)
        # 去除缓慢背景噪声，保留口令和脚步声音。
        rms=np.log(rms+1e-5)
        rms=rms-gaussian_filter1d(rms,12)
        return (rms-rms.mean())/(rms.std()+1e-9)
    a=envelope(reference_video);b=envelope(other_video)
    corr=correlate(a,b,mode='full',method='fft')
    lags=correlation_lags(len(a),len(b),mode='full')
    valid=(np.abs(lags)<=300) & (np.minimum(len(a),len(b))-np.abs(lags)>100)
    corr=np.where(valid,corr/np.maximum(1,np.minimum(len(a),len(b))-np.abs(lags)),-np.inf)
    k=int(np.argmax(corr))
    lag=int(lags[k]);score=float(corr[k])
    competitor=float(np.max(corr[np.abs(lags-lag)>10]))
    # reference_video 时间 = other_video 时间 + lag/10
    return {'reference_s_per_other_s':1.0,'reference_offset_s':lag/10,
            'correlation':round(score,4),'second_best_outside_1s':round(competitor,4),
            'reliable':bool(score>=.12 and score-competitor>=.03),
            'method':'audio_envelope_correlation'}


def synchronize_block(block, ffmpeg='ffmpeg', folder=None):
    """对现有姿态文件生成自动同步质量报告和带映射时间的 CSV。"""
    from pipeline import rows, write_csv
    folder=folder or Path(__file__).resolve().parent/'results'/block.name
    quality=json.loads((folder/'quality.json').read_text(encoding='utf-8'))
    views=quality['views']
    videos={p.parent.name:p for p in (block/'video').rglob('*.mp4')}
    imu=folder/'imu_processed.csv'
    # 选高识别率视角直接匹配 IMU。
    direct={}
    for view in views:
        try:
            direct[view]=estimate(folder/f'pose_{view}.csv',imu,block/'events.csv')
        except ValueError as e:
            direct[view]={'reliable':False,'reason':str(e)}
    preferred=max((v for v in direct if direct[v].get('reliable')),key=lambda v:direct[v]['correlation'],default=None)
    for view in views:
        selected=direct[view]
        if preferred and view!=preferred:
            try:
                audio=audio_offset(videos[preferred],videos[view],ffmpeg)
                if audio['reliable']:
                    ref=direct[preferred]
                    selected={'method':'audio_to_video_then_video_to_imu',
                              'imu_intercept_s':round(ref['imu_intercept_s']+ref['imu_s_per_video_s']*audio['reference_offset_s'],4),
                              'imu_s_per_video_s':ref['imu_s_per_video_s'],
                              'reliable':True,'audio':audio,'reference_view':preferred,
                              'reference_motion':ref}
            except (ValueError,OSError, __import__('subprocess').CalledProcessError) as e:
                selected['audio_error']=str(e)
        views[view]['sync']=selected
        path=folder/f'pose_{view}.csv'
        records=rows(path)
        if selected.get('reliable'):
            for r in records:
                r['aligned_imu_elapsed_s']=round(selected['imu_intercept_s']+selected['imu_s_per_video_s']*float(r['video_s']),6)
        else:
            for r in records: r['aligned_imu_elapsed_s']=''
        if records: write_csv(path,records,list(records[0]))
    quality['sync_method_note']='自动同步由动作相关性和双视频音频相关性推断，需评估精度；不使用人工锚点。reliable=false 不输出对齐时间。'
    (folder/'quality.json').write_text(json.dumps(quality,ensure_ascii=False,indent=2),encoding='utf-8')
    return quality
