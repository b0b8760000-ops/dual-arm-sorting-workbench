"""Offline physical-unit inputs. No controller, camera or conveyor operations."""
import math
import numpy as np
from .continuous_motion import create_continuous_curve,verify_continuous_curve,sample_continuous_time

SPEED_LIMITS=[85,60,65,200,200,450]

FIELDS={'arm_speed_deg_s','arm_accel_deg_s2','suction_delay_s','release_delay_s','belt_speed_mm_s','capture_mode'}
def _finite(v):
    if isinstance(v,bool) or not isinstance(v,(int,float)):return False
    try:return math.isfinite(v)
    except OverflowError:return False
def validate_motion(value,allow_missing=False):
    if not isinstance(value,dict) or set(value)-FIELDS:raise ValueError('速度設定格式不符。')
    if value.get('capture_mode','stopped')!='stopped':raise ValueError('目前僅接受停帶抓取；輸送帶速度用於帶速試跑，尚未完成追蹤抓取。')
    out={}
    for key,label,maximum,zero in [('arm_speed_deg_s','手臂關節速度',450,False),('arm_accel_deg_s2','手臂加速度',10000,False),('suction_delay_s','真空建立時間',60,True),('release_delay_s','釋放等待時間',60,True),('belt_speed_mm_s','輸送帶速度',2000,True)]:
        v=value.get(key)
        if allow_missing and v is None and key!='belt_speed_mm_s':out[key]=None;continue
        if not _finite(v) or (v<0 if zero else v<=0) or v>maximum:raise ValueError(f'請填寫{label}。')
        out[key]=float(v)
    return dict(out,capture_mode='stopped')

def timing_summary(plan,motion,validation=None):
    """Same continuous vertical curves as the viewer; not calibrated."""
    motion=validate_motion(motion);duration=0.;segments=[]
    for index,stage in enumerate(plan['stages']):
        raw=[np.asarray(q,dtype=float) for q in stage['angles_rad']];path=[raw[0]];prior=None
        for i in range(1,len(raw)):
            d=raw[i]-raw[i-1];n=float(np.linalg.norm(d))
            if n<1e-12:continue
            direction=d/n
            if prior is not None and np.any(np.abs(direction-prior)>1e-7):path.append(raw[i-1])
            prior=direction
        if np.linalg.norm(path[-1]-raw[-1])>1e-12:path.append(raw[-1])
        vertical=stage['name'] in ('descend_to_pick','lift','release_position','retreat')
        if vertical and plan.get('schema')=='mirobot-plan/v1' and validation is None:raise ValueError('垂直連續軌跡必須通過模型驗證才能播放。')
        curve=create_continuous_curve(path,motion['arm_speed_deg_s'],motion['arm_accel_deg_s2'],SPEED_LIMITS) if vertical else None
        if curve:
            verification=verify_continuous_curve(curve,stage,validation);end=duration+curve['duration_s']
            segments.append(dict(kind='move',interpolation='pchip-quintic',start_s=duration,end_s=end,stage=stage['name'],index=index,from_angles_rad=path[0].tolist(),to_angles_rad=path[-1].tolist(),curve=curve,verification=verification));duration=end
        for before,after in ([] if curve else zip(path,path[1:])):
            degrees=np.abs(after-before)*180/math.pi;active=degrees>1e-10
            if not np.any(active):continue
            speed=float(np.min(np.minimum(motion['arm_speed_deg_s'],np.array(SPEED_LIMITS))[active]/degrees[active]));accel=float(np.min(motion['arm_accel_deg_s2']/degrees[active]))
            ramp=min(speed/accel,math.sqrt(1/accel));peak=accel*ramp;cruise=max(0,(1-peak*ramp)/peak);end=duration+2*ramp+cruise
            segments.append(dict(kind='move',start_s=duration,end_s=end,stage=stage['name'],index=index,from_angles_rad=before.tolist(),to_angles_rad=after.tolist(),ramp_s=ramp,normalized_accel=accel));duration=end
        reason='vacuum_build' if stage['name']=='descend_to_pick' else 'vacuum_release' if stage['name']=='release_position' else None
        dwell=motion['suction_delay_s'] if reason=='vacuum_build' else motion['release_delay_s'] if reason=='vacuum_release' else 0
        if dwell>0:segments.append(dict(kind='hold',reason=reason,start_s=duration,end_s=duration+dwell,stage=stage['name'],index=index));duration+=dwell
    return dict(schema='mirobot-timing/v1',algorithm='continuous-vertical/v2',duration_s=duration,segments=segments,motion=motion,calibration_status='parameters_only',clock_scale=1,model='C1 shape-preserving vertical joint curves with bounded quintic stage timing; stage endpoints at rest; other legs use synchronized trapezoids; jerk and controller blending not identified')


def timed_sample(plan, elapsed_s):
    """Evaluate the server's validated model timeline, including vacuum dwell."""
    timing = plan['timing']
    segments = timing['segments']
    low, high = 0, len(segments) - 1
    while low < high:
        mid = (low + high) // 2
        if segments[mid]['end_s'] <= elapsed_s:
            low = mid + 1
        else:
            high = mid
    segment = segments[low]
    stage = plan['stages'][segment['index']]
    duration = segment['end_s'] - segment['start_s']
    t = min(duration, max(0., elapsed_s - segment['start_s']))
    if segment['kind'] == 'hold':
        angles = stage['angles_rad'][-1][:]
    elif 'curve' in segment:
        angles = sample_continuous_time(segment['curve'], t)['angles']
    else:
        ramp, accel = segment['ramp_s'], segment['normalized_accel']
        if t < ramp:
            fraction = .5 * accel * t * t
        elif t > duration - ramp:
            fraction = 1 - .5 * accel * (duration - t) ** 2
        else:
            fraction = accel * ramp * (t - .5 * ramp)
        angles = [a + (b - a) * fraction for a, b in zip(segment['from_angles_rad'], segment['to_angles_rad'])]
    return dict(stage=stage['name'], carrying=stage['carrying'], angles_rad=angles,
                holding=segment.get('reason'))
