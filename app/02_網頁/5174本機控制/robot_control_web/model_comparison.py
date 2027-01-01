"""Bounded observation recorder. Never connects, homes or dispatches motion.

Existing SDK status updates are copied to a bounded queue; the observer does
no I/O or FK in the controller thread. Recording itself performs no serial
queries: installed SDK transport loops do not provide a total-time bound.
Controller-reported pose is not independently measured physical truth.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timezone
import csv
import io
import json
import math
import hashlib
from pathlib import Path
from queue import Queue, Empty
from threading import Event, RLock, Thread
import time
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import Response
from .motion_analysis import analyze_record, VERSION as ANALYSIS_VERSION

MAX_EVENTS = 10000
COMMAND_PATHS = {
    '/api/right-arm/cartesian-jog', '/api/right-arm/cartesian-target',
    '/api/right-arm/joint-jog', '/api/right-arm/joint-target',
    '/api/right-arm/suction', '/api/motion/stop',
    '/api/hardware/initialize', '/api/hardware/home',
}


def command_path(path):
    if path.startswith('/api/arms/right/'):
        action = path.removeprefix('/api/arms/right/')
        prefix = '/api/hardware/' if action in {'initialize', 'home'} else '/api/right-arm/'
        path = prefix + action
    return path in COMMAND_PATHS or (path.startswith('/api/right-arm/') and path.endswith('/execute'))


def utc():
    return datetime.now(timezone.utc).isoformat()


def finite(value):
    try: return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    except OverflowError: return False


def bounded(value, low, high, label):
    if not finite(value) or not low <= value <= high:
        raise ValueError(f'{label} must be between {low} and {high}.')
    return float(value)


def _arm_connected(arm):
    """Read the SDK transport flag only; never probe or reconnect hardware."""
    if arm is None:return False
    try:
        # WlkataMirobot.is_connected delegates to serial_device.is_open.
        # Keep connected support for existing adapters and test doubles.
        flag=getattr(arm,'is_connected',None)
        if flag is None:flag=getattr(arm,'connected',False)
        return (flag() if callable(flag) else flag) is True
    except Exception:
        return False


class ComparisonRecorder:
    def __init__(self, root, arm_getter, ready, guard, model_factory=None):
        self.root = Path(root)
        self.arm_getter, self.ready, self.guard = arm_getter, ready, guard
        self.model_factory = model_factory
        self.lock = RLock()
        self.analysis_lock = RLock()
        self.active = None
        self.thread = None
        self.hook = None
        self.queue = Queue(maxsize=2048)
        self.dropped = 0
        self.done = Event()
        # Persisted in-progress sessions cannot resume across server restarts.
        if self.root.exists():
            for path in self.root.glob('*/record.json'):
                try:
                    record = json.loads(path.read_text('utf-8'))
                    if record.get('state') == 'recording':
                        record.update(state='interrupted', stop_reason='server_restarted', ended_at=utc())
                        self._write(record)
                except (OSError, ValueError):
                    continue

    def _write(self, record):
        directory = self.root / record['id']
        directory.mkdir(parents=True, exist_ok=True)
        target = directory / 'record.json'
        temp = target.with_suffix('.tmp')
        temp.write_text(json.dumps(record, ensure_ascii=False, allow_nan=False), encoding='utf-8')
        temp.replace(target)
        metadata={k:record.get(k) for k in ('id','name','state','started_at','ended_at','mode')}
        meta=directory/'metadata.json'
        meta_temp=meta.with_suffix('.tmp')
        meta_temp.write_text(json.dumps(metadata,ensure_ascii=False),encoding='utf-8')
        meta_temp.replace(meta)

    def _model(self):
        if self.model_factory:
            return self.model_factory()
        from .planning import PlanningService
        return PlanningService()

    def _event(self, kind, **fields):
        if not self.active:
            return None
        events = self.active['events']
        if len(events) >= MAX_EVENTS:
            self.done.set()
            return None
        event = dict(seq=len(events)+1, kind=kind, t_s=round(time.monotonic()-self.started, 6), utc=utc(), **fields)
        events.append(event)
        return event

    def start(self, payload):
        interval = bounded(payload.get('interval_ms',500), 200, 5000, 'interval_ms')
        duration = bounded(payload.get('duration_s',120), 5, 300, 'duration_s')
        polling = payload.get('supplemental_polling',False)
        if polling is not False: raise ValueError('Supplemental SDK polling is unavailable; use existing status reports.')
        mode = payload.get('mode','comparison')
        if mode not in ('comparison','angles'):
            raise ValueError('Unknown recording mode.')
        name = payload.get('name','未命名對照')
        if not isinstance(name,str) or not name.strip() or len(name)>80:
            raise ValueError('Name must contain 1–80 characters.')
        # Take the same lock as movements, before changing the SDK instance.
        with self.guard():
            with self.lock:
                if self.active:
                    raise ValueError('A recording is already active.')
                arm = self.arm_getter()
                if mode == 'comparison':
                    if not self.ready() or not _arm_connected(arm):
                        raise ValueError('請先在首頁完成連線與初始化；紀錄功能不會代為連線或移動。')
                    if not callable(getattr(arm,'_set_status',None)):
                        raise ValueError('目前 SDK 不支援所需的唯讀狀態介面。')
                model = self._model() if mode == 'comparison' else None
                self.model = model
                self.started = time.monotonic()
                self.done = Event()
                self.queue = Queue(maxsize=2048)
                self.dropped = 0
                self.active = dict(schema='mirobot-comparison/v1', id=uuid4().hex,
                    name=name.strip(), mode=mode, state='recording', started_at=utc(), ended_at=None,
                    interval_ms=interval, duration_s=duration, supplemental_polling=polling, model_revision=model.model_revision if model else None,
                    scene_revision=model.scene_revision if model else None, physical_approval=False,
                    frame='robot_base_tcp_mm', controller_feedback='unknown_encoder_or_commanded',
                    model_basis='forward_kinematics_of_controller_reported_joints' if model else None,
                    controller_cartesian_reference='unverified_do_not_subtract_from_model_tcp',
                    events=[], measurements=[], notes=payload.get('notes','')[:1000] if isinstance(payload.get('notes',''),str) else '',
                    model_snapshot={'definition':deepcopy(model._model['definition']),
                                    'tool':deepcopy(model._scene.get('assumed',{}))} if model else None)
                self.last_observation = self.started
                self.stale_reported = False
                self._event('session_started')
                try:
                    self._attach(arm)
                    self._write(self.active)
                    # Cached SDK status has unknown age. It is explicitly
                    # excluded from external-measurement comparisons.
                    if _arm_connected(arm):
                        self._queue_status(self.active['id'], getattr(arm,'status',None), 'initial_cached_snapshot')
                    self.capture_once()
                    result = deepcopy(self.active)
                    self.thread = Thread(target=self._run, name='model-comparison-recorder', daemon=True)
                    self.thread.start()
                except Exception:
                    self.done.set()
                    failed=self.active
                    failed.update(state='interrupted',ended_at=utc(),stop_reason='startup_failed')
                    self.active = None
                    self._detach()
                    if self.thread and not self.thread.is_alive(): self.thread=None
                    try: self._write(failed)
                    except Exception: pass
                    raise
                return result

    def _queue_status(self, run_id, status, source, raw=None):
        try:
            angles = status.angle
            sample = dict(run_id=run_id, received=time.monotonic(), received_utc=utc(),
                state=str(status.state), joints_deg=[float(getattr(angles,key)) for key in 'abcxyz'],
                cartesian={key:float(getattr(status.cartesian,key)) for key in 'xyzabc'},
                observation={'source':source})
            if raw is not None:
                sample['observation']['raw_reply'] = raw
            if not all(finite(v) for v in sample['joints_deg']+list(sample['cartesian'].values())):
                raise ValueError('Nonfinite controller sample')
            self.queue.put_nowait(sample)
        except Exception:
            self.dropped += 1

    def _attach(self, arm):
        original = getattr(arm, '_set_status', None)
        if not _arm_connected(arm) or not callable(original):
            return
        run_id = self.active['id']
        def observe(status):
            result = original(status)
            self._queue_status(run_id, status, 'sdk_existing_status')
            return result
        arm._set_status = observe
        self.hook = (arm, original, observe)

    def attach_angle_arm(self, arm):
        run = self.active
        if not run or run.get('mode') != 'angles':
            return
        with self.lock:
            if self.active and self.active.get('mode') == 'angles':
                self._detach()
                self._attach(arm)

    def observe_initialization_status(self, raw, status):
        run = self.active
        if not run or run.get('mode') != 'angles':
            return
        if status is not None:
            self._queue_status(run['id'], status, 'initialization_status', raw if isinstance(raw,str) else None)
        else:
            self._queue_command(run['id'], 'gap', dict(reason='initialization_incomplete_status',
                raw_reply=raw if isinstance(raw,str) else None))

    def observe_initialization_command(self, command):
        run = self.active
        if run and run.get('mode') == 'angles':
            self._queue_command(run['id'], 'serial_command', dict(command=command))

    def _detach(self):
        if self.hook:
            arm, original, observer = self.hook
            if arm._set_status is observer:
                arm._set_status = original
            self.hook = None

    def _drain(self):
        while True:
            try: sample = self.queue.get_nowait()
            except Empty: break
            if not self.active or sample['run_id'] != self.active['id']:
                continue
            if 'kind' in sample:
                event=self._event(sample['kind'],**sample['fields'])
                if event:
                    event['t_s']=round(sample['received']-self.started,6)
                    event['utc']=sample['received_utc']
                continue
            try:
                model_pose = {'model_tcp_base_mm':self.model.tcp([math.radians(v) for v in sample['joints_deg']])} if self.model else {}
                event = self._event('sample', state=sample['state'], **sample['observation'],
                    joints_deg=sample['joints_deg'], controller_cartesian=sample['cartesian'],
                    received_utc=sample['received_utc'], **model_pose)
                if event:
                    event['t_s'] = round(sample['received']-self.started,6)
                    self.last_observation = sample['received']
                    self.stale_reported = False
            except Exception:
                self._event('gap', reason='model_fk_failed')
        if self.dropped:
            self._event('gap', reason='observer_queue_or_invalid_status', count=self.dropped)
            self.dropped = 0

    def capture_once(self):
        """Flush queued observations; this method never queries the controller."""
        with self.lock:
            if not self.active: return
            self._drain()
            self._write(self.active)

    def _run(self):
        reason = 'duration_limit'
        try:
            while not self.done.is_set():
                with self.lock:
                    if not self.active: return
                    interval = self.active['interval_ms']/1000
                    duration = self.active['duration_s']
                    expected_arm = self.hook[0] if self.hook else None
                    if self.active.get('mode') != 'angles' and (
                        self.arm_getter() is not expected_arm or not self.ready() or not _arm_connected(expected_arm)
                    ):
                        self._event('gap',reason='disconnected_or_uninitialized')
                        reason='disconnected_or_uninitialized'
                        break
                if time.monotonic()-self.started >= duration: break
                with self.lock:
                    self._drain()
                    if time.monotonic()-self.last_observation > interval*2 and not self.stale_reported:
                        self._event('gap',reason='no_existing_status_updates')
                        self.stale_reported = True
                    self._write(self.active)
                if self.done.wait(interval):
                    reason = 'stopped_or_data_limit'
                    break
        except Exception:
            reason = 'recording_storage_or_worker_error'
        finally:
            self._finish(reason)

    def _finish(self, reason, expected_id=None):
        analyze_id=None
        with self.lock:
            if self.active and (expected_id is None or self.active['id']==expected_id):
                self._drain()
                self._event('session_stopped', reason=reason)
                self.active.update(state='stopped', ended_at=utc(), stop_reason=reason)
                if self.active.get('mode') != 'angles':
                    analyze_id=self.active['id']
                try: self._write(self.active)
                finally:
                    self.active = None
                    self._detach()
        if analyze_id:
            try:self.analyze(analyze_id)
            except Exception:
                # Raw observations remain usable when optional analysis fails.
                pass

    def stop(self, expected_id=None):
        with self.lock:
            if not self.active:return {'recording':False, 'arm_stop_sent':False}
            record_id=self.active['id']
            if expected_id is not None and expected_id != record_id:
                raise ValueError('目前正在進行的是另一份紀錄，請重新整理。')
            worker=self.thread
            self.done.set()
        if worker:
            worker.join(timeout=2)
            with self.lock:
                still_recording=self.active is not None and self.active['id']==record_id
            if worker.is_alive() and still_recording:
                raise ValueError('紀錄正在結束，請稍後重新整理；未發送手臂停止指令。')
        self._finish('operator_stop',expected_id=record_id)
        return {'recording':False, 'arm_stop_sent':False}

    @staticmethod
    def _analysis_digest(record):
        inputs={key:record.get(key) for key in ('id','state','events','model_revision','scene_revision','controller_feedback')}
        return hashlib.sha256(json.dumps(inputs,sort_keys=True,allow_nan=False,separators=(',',':')).encode('utf-8')).hexdigest()

    def analyze(self, record_id):
        """Pure post-processing; never acquires a controller lock or calls SDK."""
        with self.analysis_lock:
            record=self.get(record_id)
            if record['state']=='recording':raise ValueError('請先結束紀錄，再分析動作。')
            digest=self._analysis_digest(record)
            previous=record.get('motion_analysis',{})
            if previous.get('input_sha256')==digest and previous.get('engine_version')==ANALYSIS_VERSION:return previous
            result=analyze_record(record)
            result['input_sha256']=digest
            with self.lock:
                current=self.get(record_id)
                if self._analysis_digest(current)!=digest:raise ValueError('紀錄已變更，請重新分析。')
                current.pop('summary',None)
                current['motion_analysis']=result
                self._write(current)
            return deepcopy(result)

    def save_candidate(self, record_id, payload):
        result=self.analyze(record_id)
        segment_id=payload.get('segment_id')
        name=payload.get('name','')
        if not isinstance(name,str) or not name.strip() or len(name)>80:raise ValueError('請填寫 1–80 字的候選設定名稱。')
        candidates=[c for c in result['candidates'] if c['segment_id']==segment_id]
        if len(candidates)!=1:raise ValueError('這個動作沒有可保存的單軸候選參數。')
        candidate=dict(schema='mirobot-motion-candidate/v1',id=uuid4().hex,name=name.strip(),saved_at=utc(),
            engine_version=ANALYSIS_VERSION,input_sha256=result['input_sha256'],physical_approval=False,auto_applied=False,
            model_revision=result['model_revision'],scene_revision=result['scene_revision'],**candidates[0])
        with self.lock:
            record=self.get(record_id)
            if self._analysis_digest(record)!=result['input_sha256']:raise ValueError('來源已變更，請重新分析。')
            saved=record.setdefault('motion_candidates',[])
            if len(saved)>=32:raise ValueError('每次紀錄最多保存 32 組候選設定。')
            # Saving the same source segment is idempotent.
            existing=next((c for c in saved if c['segment_id']==segment_id and c['input_sha256']==result['input_sha256']),None)
            if existing:return deepcopy(existing)
            saved.append(candidate);record.pop('summary',None);self._write(record)
        return candidate

    def save_motion_evidence(self, record_id, payload):
        filename=payload.get('filename','');view=payload.get('view');fps=payload.get('fps')
        if not isinstance(filename,str) or not filename.strip() or len(filename)>240:raise ValueError('請填寫影片檔名（最多 240 字）。')
        if view not in ('top','side','axis','overview'):raise ValueError('請選擇錄影機位。')
        fps=bounded(fps,1,1000,'fps')
        start=payload.get('video_start_s');end=payload.get('video_stop_s')
        if (start is None)!=(end is None):raise ValueError('起動與停止秒數需同時填寫，或同時留空。')
        if start is not None:
            start=bounded(start,0,86400,'video_start_s');end=bounded(end,start,86400,'video_stop_s')
            if end<=start:raise ValueError('停止秒數必須晚於起動秒數。')
        evidence=dict(filename=filename.strip(),view=view,fps=fps,video_start_s=start,video_stop_s=end,
            video_duration_s=end-start if start is not None else None,
            notes=str(payload.get('notes',''))[:1000],saved_at=utc(),
            meaning='manual_video_metadata_not_automatic_vision_or_timestamp_synchronization')
        with self.lock:
            record=self.get(record_id)
            if record['state']=='recording':raise ValueError('請先結束紀錄再關聯影片。')
            record['motion_evidence']=evidence;record.pop('summary',None);self._write(record)
        return evidence

    def close(self):
        self.stop()

    def command_request(self, path, payload):
        if not command_path(path): return None
        record=self.active
        if not record: return None
        command_id = record['id']+':'+uuid4().hex
        allowed = {'pose','speed','axis','increment','increment_mm','increment_deg','joint','joint_index','action','confirmed','x','y','z','target'}
        clean = {k:v for k,v in payload.items() if k in allowed}
        try:
            if len(json.dumps(clean,allow_nan=False).encode('utf-8'))>2048:
                clean={'omitted':'payload_exceeded_2KiB'}
        except (ValueError,TypeError,RecursionError): return None
        self._queue_command(record['id'],'command_request',dict(command_id=command_id,path=path,payload=clean,
            meaning='HTTP_request_intent_not_serial_dispatch'))
        return command_id

    def _queue_command(self, run_id, kind, fields):
        try:
            self.queue.put_nowait(dict(run_id=run_id,kind=kind,fields=fields,
                received=time.monotonic(),received_utc=utc()))
        except Exception:
            self.dropped+=1

    def command_response(self, token, status):
        if not token: return
        record=self.active
        if record and token.startswith(record['id']+':'):
            self._queue_command(record['id'],'command_response',dict(command_id=token,http_status=status,
                meaning='HTTP_response_not_independent_physical_completion'))

    def listing(self):
        with self.lock:
            records=[]
            if self.root.exists():
                paths=sorted(self.root.glob('*/record.json'),key=lambda p:p.stat().st_mtime,reverse=True)[:50]
                for path in paths:
                    try:
                        metadata=path.with_name('metadata.json')
                        item=json.loads((metadata if metadata.exists() else path).read_text('utf-8'))
                        if item.get('state')=='recording' and (not self.active or self.active['id']!=item['id']):
                            item['state']='interrupted'
                        records.append({k:item.get(k) for k in ('id','name','state','started_at','ended_at','mode')})
                    except (OSError,ValueError): continue
            records.sort(key=lambda r:r['started_at'], reverse=True)
            return {'active_id':self.active['id'] if self.active else None,
                    'active_mode':self.active.get('mode') if self.active else None,'records':records}

    def get(self, record_id):
        if not isinstance(record_id,str) or len(record_id)!=32 or any(c not in '0123456789abcdef' for c in record_id):
            raise ValueError('Invalid record id.')
        with self.lock:
            if self.active and self.active['id']==record_id:
                record=deepcopy(self.active)
            else:
                path=self.root/record_id/'record.json'
                if not path.exists(): raise FileNotFoundError('Record not found.')
                record=json.loads(path.read_text('utf-8'))
                if record.get('state')=='recording':
                    record.update(state='interrupted',stop_reason='recorder_not_running')
        samples=sorted((e for e in record['events'] if e['kind']=='sample' and e['source'] in ('sdk_existing_status','initialization_status')),key=lambda e:e['t_s'])
        errors=[m['distance_error_mm'] for m in record['measurements']]
        record['summary']=dict(sample_count=len(samples), cached_snapshot_count=sum(e.get('source')=='initial_cached_snapshot' for e in record['events']), gap_count=sum(e['kind']=='gap' for e in record['events']),
            command_count=sum(e['kind']=='command_request' for e in record['events']), measurement_count=len(errors),
            position_rmse_mm=math.sqrt(sum(v*v for v in errors)/len(errors)) if errors else None,
            max_position_error_mm=max(errors) if errors else None,
            actual_interval_max_s=max((b['t_s']-a['t_s'] for a,b in zip(samples,samples[1:])),default=None))
        return record

    def measure(self, record_id, payload):
        with self.lock:
            record=self.get(record_id)
            if record['state']=='recording': raise ValueError('請先結束紀錄，再登錄對應的外部量測。')
            if payload.get('frame_confirmed') is not True:
                raise ValueError('請確認量測是手臂基座座標系的吸嘴底緣中心。')
            seq=payload.get('sample_id')
            sample=next((e for e in record['events'] if e['kind']=='sample' and e['seq']==seq),None)
            if not sample or sample['state']!='Idle' or sample['source']!='sdk_existing_status':
                raise ValueError('尺量對照只能選擇新回報的 Idle 樣本；初始快照的時間未確認。')
            xyz=payload.get('xyz_mm')
            if not isinstance(xyz,list) or len(xyz)!=3 or not all(finite(v) and abs(v)<=5000 for v in xyz):
                raise ValueError('XYZ must contain three finite millimetre coordinates.')
            source=payload.get('source')
            if source not in ('ruler','camera','other'): raise ValueError('Select measurement source.')
            uncertainty=payload.get('uncertainty_mm')
            if uncertainty is not None: uncertainty=bounded(uncertainty,0,1000,'uncertainty_mm')
            delta=[float(a)-b for a,b in zip(xyz,sample['model_tcp_base_mm'])]
            record['measurements'].append(dict(sample_id=seq, xyz_mm=xyz, source=source,
                frame_confirmed=True, uncertainty_mm=uncertainty, recorded_at=utc(),
                delta_mm=delta, distance_error_mm=math.sqrt(sum(v*v for v in delta)),
                evidence_note=str(payload.get('evidence_note',''))[:1000]))
            if len(record['measurements'])>200: raise ValueError('Measurement limit reached (200).')
            record.pop('summary',None)
            self._write(record)
            return self.get(record_id)

    def csv(self, record_id):
        record=self.get(record_id)
        output=io.StringIO(newline='')
        writer=csv.writer(output)
        writer.writerow(['seq','kind','t_s','utc','state']+[f'J{i}_deg' for i in range(1,7)]+
                        [f'controller_{axis}' for axis in 'xyzabc']+[f'model_tcp_{axis}_mm' for axis in 'xyz']+['model_revision','scene_revision','controller_feedback','detail_json'])
        provenance=[record['model_revision'],record['scene_revision'],record['controller_feedback']]
        for event in record['events']:
            writer.writerow([event.get(k,'') for k in ('seq','kind','t_s','utc','state')]+
                event.get('joints_deg',['']*6)+[event.get('controller_cartesian',{}).get(k,'') for k in 'xyzabc']+
                event.get('model_tcp_base_mm',['']*3)+provenance+[json.dumps(event,ensure_ascii=False)])
        for measurement in record['measurements']:
            writer.writerow([measurement['sample_id'],'external_measurement','','','']+['']*15+provenance+[json.dumps(measurement,ensure_ascii=False)])
        return output.getvalue()


class ComparisonCommandMiddleware:
    """Observe allowlisted HTTP intent, preserving request/response bodies."""
    def __init__(self, app, recorder): self.app,self.recorder=app,recorder
    async def __call__(self, scope, receive, send):
        if scope['type']!='http' or scope.get('method')!='POST' or not command_path(scope.get('path','')):
            return await self.app(scope,receive,send)
        body=bytearray()
        token=None
        async def observed_receive():
            nonlocal token
            message=await receive()
            if message['type']=='http.request':
                if len(body)+len(message.get('body',b''))<=65536:
                    body.extend(message.get('body',b''))
                if not message.get('more_body',False):
                    try:
                        payload=json.loads(body)
                        if isinstance(payload,dict): token=self.recorder.command_request(scope['path'],payload)
                    except Exception: pass
            return message
        async def observed_send(message):
            if message['type']=='http.response.start':
                try: self.recorder.command_response(token,message['status'])
                except Exception: pass
            await send(message)
        await self.app(scope,observed_receive,observed_send)


def create_comparison_router(recorder):
    router=APIRouter(prefix='/api/right-arm/model-comparison',tags=['observation only'])
    async def call(method,*args):
        try: return await run_in_threadpool(method,*args)
        except FileNotFoundError as error: raise HTTPException(404,str(error)) from error
        except ValueError as error: raise HTTPException(422,str(error)) from error
        except Exception as error: raise HTTPException(409,'紀錄無法完成，請檢查連線或檔案寫入權限。') from error
    async def body(request):
        raw=bytearray()
        async for part in request.stream():
            raw.extend(part)
            if len(raw)>65536: raise HTTPException(413,'Record request exceeds 64 KiB.')
        try:
            data=json.loads(raw)
            if not isinstance(data,dict): raise ValueError('Expected an object.')
            # NaN is accepted by Python JSON unless explicitly rejected.
            json.dumps(data,allow_nan=False)
            return data
        except (ValueError,UnicodeDecodeError): raise HTTPException(422,'Invalid recording JSON.')
    @router.get('')
    async def listing(): return await call(recorder.listing)
    @router.post('/start',status_code=201)
    async def start(request:Request): return await call(recorder.start,await body(request))
    @router.post('/stop')
    async def stop(record_id: str | None = None): return await call(recorder.stop, record_id)
    @router.get('/{record_id}')
    async def get(record_id:str): return await call(recorder.get,record_id)
    @router.post('/{record_id}/measurements')
    async def measure(record_id:str,request:Request): return await call(recorder.measure,record_id,await body(request))
    @router.post('/{record_id}/analyze')
    async def analyze(record_id:str):return await call(recorder.analyze,record_id)
    @router.post('/{record_id}/candidates')
    async def candidate(record_id:str,request:Request):return await call(recorder.save_candidate,record_id,await body(request))
    @router.post('/{record_id}/video-evidence')
    async def video(record_id:str,request:Request):return await call(recorder.save_motion_evidence,record_id,await body(request))
    @router.get('/{record_id}/candidate-export')
    async def export_candidates(record_id:str):
        record=await call(recorder.get,record_id)
        bundle=dict(schema='mirobot-motion-candidates/v1',source_record_id=record_id,
            physical_approval=False,auto_applied=False,candidates=record.get('motion_candidates',[]),
            evidence=record.get('motion_evidence'),limitations=record.get('motion_analysis',{}).get('limitations',[]))
        return Response(json.dumps(bundle,ensure_ascii=False,allow_nan=False),media_type='application/json',
            headers={'Content-Disposition':f'attachment; filename="motion-candidates-{record_id}.json"'})
    @router.get('/{record_id}/export/{format}')
    async def export(record_id:str,format:str):
        if format=='json':
            value=json.dumps(await call(recorder.get,record_id),ensure_ascii=False,allow_nan=False)
            return Response(value,media_type='application/json',headers={'Content-Disposition':f'attachment; filename="comparison-{record_id}.json"'})
        if format=='csv':
            value=await call(recorder.csv,record_id)
            return Response('\ufeff'+value,media_type='text/csv',headers={'Content-Disposition':f'attachment; filename="comparison-{record_id}.csv"'})
        raise HTTPException(422,'Choose json or csv.')
    return router
