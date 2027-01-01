"""Offline identification of reported joint motion, never hardware control.

Fits bounded asymmetric rest-to-rest trapezoids to POSITION samples, using
alternating held-out samples and conservative phase-support checks. Values
are effective reported behavior for one run, not encoder truth/hardware limits.
"""
from __future__ import annotations
from copy import deepcopy
from datetime import datetime, timezone
import math
import numpy as np

VERSION = 'reported-motion-fit/1'
RULES = dict(min_samples=12, max_median_interval_s=.25, max_gap_s=.5,
             min_phase_samples=4, min_motion_deg=.5, movement_epsilon_deg=.02,
             max_relative_rmse=.01, absolute_rmse_floor_deg=.05,
             min_boundary_brackets=True, max_segments=32, max_fit_samples=400)
MOVE_PATHS={'/api/right-arm/joint-jog','/api/right-arm/joint-target',
            '/api/right-arm/cartesian-jog','/api/right-arm/cartesian-target'}


def finite(v):
    try:return isinstance(v,(int,float)) and not isinstance(v,bool) and math.isfinite(v)
    except OverflowError:return False


def _samples(events):
    quality=dict(fresh_samples=0,cached_snapshots_ignored=0,invalid_samples=0,
                 duplicate_timestamps=0,conflicting_timestamps=0,max_interval_s=None,median_interval_s=None)
    values=[]
    for e in events:
        if e.get('kind')!='sample':continue
        if e.get('source')=='initial_cached_snapshot':
            quality['cached_snapshots_ignored']+=1;continue
        q=e.get('joints_deg');t=e.get('t_s')
        if e.get('source')!='sdk_existing_status' or not finite(t) or not 0<=t<=86400 or not isinstance(q,list) or len(q)!=6 or not all(finite(v) and abs(v)<10000 for v in q):
            quality['invalid_samples']+=1;continue
        values.append(deepcopy(e))
    values.sort(key=lambda e:e['t_s'])
    clean=[]
    for e in values:
        if clean and e['t_s']<=clean[-1]['t_s']+1e-6:
            quality['duplicate_timestamps']+=1
            if max(abs(a-b) for a,b in zip(e['joints_deg'],clean[-1]['joints_deg']))>RULES['movement_epsilon_deg']:
                quality['conflicting_timestamps']+=1
            continue
        clean.append(e)
    quality['fresh_samples']=len(clean)
    if len(clean)>1:
        dt=np.diff([e['t_s'] for e in clean])
        quality.update(max_interval_s=float(max(dt)),median_interval_s=float(np.median(dt)))
    return clean,quality


def _windows(events,samples):
    requests=sorted((e for e in events if e.get('kind')=='command_request' and finite(e.get('t_s'))),key=lambda e:e['t_s'])
    responses={e.get('command_id'):e for e in events if e.get('kind')=='command_response'}
    windows=[]
    for i,req in enumerate(requests):
        path=req.get('path','')
        if path not in MOVE_PATHS and not(path.startswith('/api/right-arm/') and path.endswith('/execute')):continue
        finish=requests[i+1]['t_s'] if i+1<len(requests) else float('inf')
        points=[s for s in samples if req['t_s']<=s['t_s']<finish]
        windows.append((req,responses.get(req.get('command_id')),points))
    if not requests and samples:
        # Unknown requests: segment by explicit Run→Idle cycles where present.
        run=None
        for i,s in enumerate(samples):
            if str(s.get('state','')).lower()=='run' and run is None:run=max(0,i-1)
            elif str(s.get('state','')).lower()=='idle' and run is not None:
                windows.append((None,None,samples[run:i+1]));run=None
        if run is not None:windows.append((None,None,samples[run:]))
        if not windows:windows=[(None,None,samples)]
    return windows[:RULES['max_segments']],len(windows)>RULES['max_segments']


def _shape(times,t0,end,ta,td):
    """Unit displacement for an asymmetric rest-to-rest trapezoid."""
    duration=end-t0
    peak=1/(duration-(ta+td)/2)
    u=np.clip(times-t0,0,duration)
    return np.where(u<ta,peak*u*u/(2*ta),
        np.where(u>duration-td,1-peak*(duration-u)**2/(2*td),peak*(u-ta/2)))


def _fit(t,q,start_bracket,end_bracket):
    # Every other position is reserved for validation, not used to choose fit.
    keep=np.unique(np.linspace(0,len(t)-1,min(len(t),RULES['max_fit_samples'])).astype(int))
    t,q=t[keep],q[keep]
    direction=1 if q[-1]>=q[0] else -1
    distance=abs(float(q[-1]-q[0]));normalized=direction*(q-q[0])/distance
    train=np.arange(len(t))%2==0
    best=None
    start_values=np.linspace(*start_bracket,3);end_values=np.linspace(*end_bracket,3)
    fraction=np.unique(np.r_[np.linspace(.025,.9,28),.5])
    for start in start_values:
        for end in end_values:
            duration=end-start
            if duration<=0:continue
            ta,td=np.meshgrid(fraction*duration,fraction*duration)
            valid=(ta+td<=duration+1e-9)
            pairs=np.column_stack((ta[valid],td[valid]))
            for a,d in pairs:
                estimate=_shape(t[train],start,end,a,d)
                loss=float(np.mean((estimate-normalized[train])**2))
                if best is None or loss<best[0]:best=(loss,float(start),float(end),float(a),float(d))
    # Refine the best grid cell without nonlinear solver dependencies.
    time_step=(end_bracket[1]-start_bracket[0])*.035
    for _ in range(3):
        _,start,end,a,d=best
        for new_start in np.unique(np.clip([start-time_step/2,start,start+time_step/2],*start_bracket)):
            for new_end in np.unique(np.clip([end-time_step/2,end,end+time_step/2],*end_bracket)):
                duration=new_end-new_start
                for new_a in np.linspace(max(.005,a-time_step),min(duration,a+time_step),7):
                    for new_d in np.linspace(max(.005,d-time_step),min(duration,d+time_step),7):
                        if new_a+new_d>duration+1e-8:continue
                        pred=_shape(t[train],new_start,new_end,new_a,new_d)
                        loss=float(np.mean((pred-normalized[train])**2))
                        if loss<best[0]:best=(loss,float(new_start),float(new_end),float(new_a),float(new_d))
        time_step/=4
    _,start,end,ta,td=best
    duration=end-start;speed=distance/(duration-(ta+td)/2)
    pred=q[0]+direction*distance*_shape(t,start,end,ta,td)
    residual=pred-q
    counts=dict(accel=int(sum((t>=start-1e-6)&(t<=start+ta+1e-6))),
                cruise=int(sum((t>start+ta+1e-6)&(t<end-td-1e-6))),
                decel=int(sum((t>=end-td-1e-6)&(t<=end+1e-6))))
    phase_tolerance=max(.01,float(np.median(np.diff(t)))*1.5)
    cruise_observed=(duration-ta-td)>phase_tolerance and counts['cruise']>=RULES['min_phase_samples']
    return dict(start_s=start,end_s=end,accel_duration_s=ta,decel_duration_s=td,
                cruise_duration_s=max(0.,duration-ta-td),speed_deg_s=speed,
                accel_deg_s2=speed/ta,decel_deg_s2=speed/td,
                cruise_observed=bool(cruise_observed),cruise_speed_deg_s=speed if cruise_observed else None,
                train_rmse_deg=float(np.sqrt(np.mean(residual[train]**2))),
                validation_rmse_deg=float(np.sqrt(np.mean(residual[~train]**2))),
                max_error_deg=float(max(abs(residual))),phase_samples=counts,
                fitted_points=[dict(t_s=float(time),angle_deg=float(angle)) for time,angle in zip(t,pred)])


def _axis(samples,joint,has_command):
    t=np.array([s['t_s'] for s in samples]);q=np.array([s['joints_deg'][joint] for s in samples])
    delta=np.diff(q);dt=np.diff(t)
    active=np.flatnonzero(abs(delta)>RULES['movement_epsilon_deg'])
    if not len(active) or np.ptp(q)<RULES['min_motion_deg']:return None
    first,last=int(active[0]),int(active[-1])+1
    # Retain nearest explicit stationary brackets; state labels alone aren't
    # sufficient, displacement and monotonicity are checked below as well.
    before=[i for i in range(first+1) if str(samples[i].get('state','')).lower()=='idle']
    after=[i for i in range(last,len(samples)) if str(samples[i].get('state','')).lower()=='idle']
    begin=before[-1] if before else max(0,first-1)
    finish=after[0] if after else min(len(samples)-1,last+1)
    points=samples[begin:finish+1]
    t=t[begin:finish+1];q=q[begin:finish+1];dt=np.diff(t);delta=np.diff(q)
    sign=1 if q[-1]>=q[0] else -1
    issues=[]
    if not before or not after:issues.append('missing_idle_boundary')
    if len(t)<RULES['min_samples'] or np.median(dt)>RULES['max_median_interval_s']:issues.append('sparse_sampling')
    if any(dt>RULES['max_gap_s']):issues.append('sample_gap')
    if np.sum(np.maximum(0,-sign*delta))>max(.1,.02*abs(q[-1]-q[0])):issues.append('direction_reversal_or_noise')
    if not has_command:issues.append('missing_command_provenance')
    trace=[]
    for i,point in enumerate(points):
        velocity=None if i==0 or dt[i-1]>RULES['max_gap_s'] else float(delta[i-1]/dt[i-1])
        trace.append(dict(t_s=float(t[i]),angle_deg=float(q[i]),velocity_deg_s=velocity,sample_id=point.get('seq')))
    result=dict(joint=f'J{joint+1}',direction=sign,sample_count=len(t),start_s=float(t[0]),end_s=float(t[-1]),
                displacement_deg=float(q[-1]-q[0]),max_interval_s=float(max(dt)),
                interval_speed_peak_deg_s=float(max(abs(delta[dt<=RULES['max_gap_s']]/dt[dt<=RULES['max_gap_s']]))) if any(dt<=RULES['max_gap_s']) else None,
                average_speed_deg_s=abs(float(q[-1]-q[0]))/float(t[-1]-t[0]),
                issues=issues,status='speed_only',fit=None,trace=trace)
    if issues:return result
    # A Run sample must be bracketed by Idle to define t0 and t_end ranges.
    runs=[i for i,p in enumerate(points) if str(p.get('state','')).lower()=='run']
    if not runs or runs[0]==0 or runs[-1]==len(points)-1:
        issues.append('missing_run_boundary');return result
    result['fit']=fit=_fit(t,q,(float(t[runs[0]-1]),float(t[runs[0]])),(float(t[runs[-1]]),float(t[runs[-1]+1])))
    if min(fit['phase_samples']['accel'],fit['phase_samples']['decel'])<RULES['min_phase_samples']:issues.append('ramps_under_sampled')
    tolerance=max(RULES['absolute_rmse_floor_deg'],abs(result['displacement_deg'])*RULES['max_relative_rmse'])
    if fit['validation_rmse_deg']>tolerance or fit['max_error_deg']>3*tolerance:issues.append('profile_mismatch')
    if max(fit['accel_deg_s2'],fit['decel_deg_s2'])>10000:issues.append('fit_out_of_range')
    result['status']='candidate' if not issues else 'speed_only'
    return result


def analyze_record(record):
    events=record.get('events',[])
    if not isinstance(events,list) or len(events)>10000 or not all(isinstance(e,dict) for e in events):
        raise ValueError('Analysis accepts at most 10000 structured events.')
    samples,quality=_samples(events)
    windows,truncated=_windows(events,samples)
    segments=[];candidates=[]
    for req,res,points in windows:
        if len(points)<2:continue
        success=res is not None and isinstance(res.get('http_status'),int) and 200<=res['http_status']<300
        axes=[axis for j in range(6) if (axis:=_axis(points,j,req is not None and success))]
        if not axes:continue
        index=len(segments)+1
        payload=(req or {}).get('payload',{})
        speed=payload.get('speed') if isinstance(payload,dict) else None
        issues=[]
        if len(axes)>1:issues.append('multi_axis_motion')
        if not req:issues.append('missing_command_provenance')
        elif not success:issues.append('command_not_successfully_observed')
        if quality['conflicting_timestamps']:issues.append('conflicting_timestamps')
        if record.get('state')!='stopped':issues.append('record_not_cleanly_stopped')
        if req and req.get('path') not in ('/api/right-arm/joint-jog','/api/right-arm/joint-target'):issues.append('unsupported_command_for_candidate')
        if req and req.get('path')=='/api/right-arm/joint-jog' and len(axes)==1:
            requested=payload.get('joint')
            if isinstance(requested,int) and not isinstance(requested,bool):requested=f'J{requested}'
            if requested!=axes[0]['joint']:issues.append('command_axis_mismatch')
        segment=dict(id=index,path=(req or {}).get('path'),command_id=(req or {}).get('command_id'),
            command_speed=speed if finite(speed) else None,axes=axes,issues=issues,
            status='rejected_command' if req and res and not success else ('candidate' if not issues and all(a['status']=='candidate' for a in axes) else 'speed_only'))
        if req:
            run=next((s for s in points if str(s.get('state','')).lower()=='run'),None)
            idle=next((s for s in points if run and s['t_s']>run['t_s'] and str(s.get('state','')).lower()=='idle'),None)
            segment['request_to_first_run_report_s']=max(0,run['t_s']-req['t_s']) if run else None
            segment['request_to_idle_report_s']=max(0,idle['t_s']-req['t_s']) if idle else None
            segment['http_response_interval_s']=res['t_s']-req['t_s'] if res and finite(res.get('t_s')) and res['t_s']>=req['t_s'] else None
        if segment['status']=='candidate':
            axis=axes[0];fit=axis['fit']
            candidates.append(dict(joint=axis['joint'],direction=axis['direction'],source_record_id=record.get('id'),segment_id=index,
                command_speed_deg_s=float(speed) if finite(speed) and req.get('path') in ('/api/right-arm/joint-jog','/api/right-arm/joint-target') else None,
                observed_peak_speed_deg_s=fit['speed_deg_s'],cruise_speed_deg_s=fit['cruise_speed_deg_s'],
                effective_accel_deg_s2=fit['accel_deg_s2'],effective_decel_deg_s2=fit['decel_deg_s2'],
                displacement_deg=axis['displacement_deg'],validation_rmse_deg=fit['validation_rmse_deg'],
                source='controller_reported_joint_positions',independently_verified=False))
        segments.append(segment)
    return dict(schema='mirobot-motion-analysis/v1',engine_version=VERSION,generated_at=datetime.now(timezone.utc).isoformat(),
        source_record_id=record.get('id'),model_revision=record.get('model_revision'),scene_revision=record.get('scene_revision'),
        status='candidate_available' if candidates else ('speed_only' if segments else 'insufficient_data'),
        physical_approval=False,auto_applied=False,controller_feedback=record.get('controller_feedback','unknown'),
        quality=quality,rules=deepcopy(RULES),segments=segments,candidates=candidates,segments_truncated=truncated,
        method='asymmetric_rest_to_rest_position_fit_with_alternating_holdout',
        limitations=['not_hardware_limits','controller_feedback_not_independently_verified','receive_time_includes_transport_delay',
                     'http_response_is_not_physical_completion','within_run_holdout_is_not_external_validation',
                     'single_axis_candidates_not_multi_axis_feedrate_calibration','no_vacuum_or_external_video_analysis'])
