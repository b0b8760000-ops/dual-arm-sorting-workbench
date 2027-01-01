"""Bounded offline right-arm planning. Dependencies: Python standard library/NumPy.

The accepted mesh enclosures are frozen in JSON. This module neither imports the
controller, serial libraries nor any hardware API. A sampled plan is a simulation
and never supplies physical approval. Keep mathematical behavior in sync with the
pure browser module ``viewer/dist/planner.js``.
"""
from __future__ import annotations
import json
import math
import hashlib
from pathlib import Path
import numpy as np
from .physical_motion import validate_motion, timing_summary
from .six_axis_ik import solve_six_axis_pose

ZERO = np.zeros(6)
MAX_STATES = 25000
MAX_EDGES = 256
EPS = 1e-6

def _finite(value):
    if not isinstance(value, (int, float, np.integer, np.floating)) or isinstance(value, (bool, np.bool_)):
        return False
    try:
        return math.isfinite(value)
    except (OverflowError, ValueError):
        return False

def _finite_tree(value):
    if isinstance(value,(float,int)) and not math.isfinite(value):
        raise ValueError('Assets contain non-finite values')
    if isinstance(value,dict):
        for v in value.values():_finite_tree(v)
    elif isinstance(value,list):
        for v in value:_finite_tree(v)

def _vector(value,n,label):
    if not isinstance(value,(list,tuple,np.ndarray)) or len(value)!=n or not all(_finite(v) for v in value):
        raise ValueError(f'{label} must contain {n} finite numbers')
    return np.asarray(value,dtype=float)

def _rotation(axis,angle):
    axis=np.asarray(axis,dtype=float);length=np.linalg.norm(axis)
    if length<1e-12:raise ValueError('Degenerate model axis')
    x,y,z=axis/length;c=math.cos(angle);s=math.sin(angle)
    K=np.array([[0,-z,y],[z,0,-x],[-y,x,0]])
    return c*np.eye(3)+(1-c)*np.outer(axis/length,axis/length)+s*K

def _transform(xyz=(0,0,0),rpy=(0,0,0)):
    T=np.eye(4);a,b,c=rpy
    T[:3,:3]=_rotation((0,0,1),c) @ _rotation((0,1,0),b) @ _rotation((1,0,0),a)
    T[:3,3]=xyz
    return T

def _paired_separations(ca,ra,ha,cb,rb,hb):
    aa=ra.transpose(0,2,1);bb=rb.transpose(0,2,1)
    cross=np.cross(aa[:,:,None,:],bb[:,None,:,:]).reshape(len(ca),9,3)
    axes=np.concatenate((aa,bb,cross),axis=1)
    length=np.linalg.norm(axes,axis=2);valid=length>1e-8
    axes=axes/np.where(valid,length,1)[...,None]
    gap=np.abs(np.einsum('nki,ni->nk',axes,cb-ca))
    gap-=np.einsum('nkj,nj->nk',np.abs(np.einsum('nki,nji->nkj',axes,aa)),ha)
    gap-=np.einsum('nkj,nj->nk',np.abs(np.einsum('nki,nji->nkj',axes,bb)),hb)
    gap[~valid]=-np.inf
    return gap.max(axis=1)

def sat_separation(a,b):
    """Maximum SAT gap, a lower bound on positive Euclidean clearance (mm)."""
    values=[]
    for box in (a,b):
        c=_vector(box['centre'],3,'centre');h=_vector(box['half'],3,'half')
        r=np.asarray(box['rotation'],dtype=float)
        if r.shape!=(3,3) or not np.isfinite(r).all():raise ValueError('rotation must be finite 3x3')
        values.extend((c[None],r[None],h[None]))
    return float(_paired_separations(*values)[0])

def _broad_separations(ca,ra,ha,cb,rb,hb,threshold):
    wa=np.einsum('nij,nj->ni',np.abs(ra),ha);wb=np.einsum('nij,nj->ni',np.abs(rb),hb)
    gap=(np.abs(cb[None]-ca[:,None])-wa[:,None]-wb[None]).max(axis=2)
    ia,ib=np.where(gap<threshold)
    if len(ia):gap[ia,ib]=_paired_separations(ca[ia],ra[ia],ha[ia],cb[ib],rb[ib],hb[ib])
    return gap

class _SearchLimit(Exception):pass

class _Context:
    """Collision cache belongs to a single immutable scene and single request."""
    def __init__(self,planner):
        self.p=planner;self.cache={};self.checks=0;self.edges=0

    def state(self,q,load=None):
        p=self.p;q=_vector(q,6,'joint angles')
        if np.any(q<p.joint_limits[:,0]-1e-10) or np.any(q>p.joint_limits[:,1]+1e-10):
            return dict(valid=False,min_clearance=None,reason='joint limits')
        key=(tuple(q),None if load is None else tuple(load))
        if key in self.cache:return self.cache[key]
        self.checks+=1
        if self.checks>MAX_STATES:raise _SearchLimit('Finite search state budget exhausted')
        c,r,h,names,groups=p._boxes(q,load);moving=groups!=0
        cm,rm,hm=c[moving],r[moving],h[moving]
        nm=np.array(names,dtype=object)[moving];gm=groups[moving]
        env=_broad_separations(cm,rm,hm,p.centres,p.rotations,p.halves,p.A['collision_margin'])
        margins=np.full(env.shape,p.A['collision_margin'],dtype=float)
        if load is not None:margins[gm==5,0:2]=0
        violations=env-margins;i,j=np.unravel_index(np.argmin(violations),violations.shape)
        min_env=float(np.where(margins>0,env,np.inf).min())
        if violations[i,j]<-EPS:
            result=dict(valid=False,min_clearance=min_env,reason=f'{nm[i]} / {p.obstacles[j]["name"]}')
        else:
            g1,g2=groups[:,None],groups[None,:]
            mask=np.triu(np.abs(g1-g2)>1,1)
            if load is not None:mask[-1,:]=False;mask[:,-1]=groups<=3
            ia,ib=np.where(mask);wa=np.einsum('nij,nj->ni',np.abs(r),h)
            gap=(np.abs(c[ib]-c[ia])-wa[ia]-wa[ib]).max(axis=1)
            close=gap<p.A['self_collision_margin']
            if np.any(close):
                ai,bi=ia[close],ib[close]
                gap[close]=_paired_separations(c[ai],r[ai],h[ai],c[bi],r[bi],h[bi])
            k=int(np.argmin(gap));valid=bool(gap[k]>=p.A['self_collision_margin']-EPS)
            result=dict(valid=valid,min_clearance=min_env,reason='' if valid else f'self: {names[ia[k]]} / {names[ib[k]]}')
        self.cache[key]=result
        return result

    def edge(self,a,b,load=None):
        self.edges+=1
        if self.edges>MAX_EDGES:raise _SearchLimit('Finite search edge budget exhausted')
        a,b=np.asarray(a),np.asarray(b)
        motion=float(np.dot(self.p.bounds,np.abs(b-a)))
        count=max(1,math.ceil(motion/self.p.S['max_mesh_motion_per_step']))
        minimum=math.inf;path=[]
        for i in range(count+1):
            t=i/count;q=a.copy() if i==0 else b.copy() if i==count else (1-t)*a+t*b
            check=self.state(q,load)
            if not check['valid']:return dict(reason=check['reason'])
            minimum=min(minimum,check['min_clearance']);path.append(q.tolist())
        return dict(min_clearance=minimum,joint_travel=float(np.abs(b-a).sum()),samples=count+1,path=path)

class PlanningService:
    def __init__(self,assets_dir=None,*,model=None,scene=None):
        assets=Path(assets_dir) if assets_dir else Path(__file__).with_name('planning_assets')
        integrity_path=assets/'integrity.json'
        integrity=json.loads(integrity_path.read_text(encoding='utf-8')) if (model is None or scene is None) and integrity_path.exists() else None
        def load_asset(name):
            raw=(assets/name).read_bytes()
            if integrity is not None and integrity.get(name)!=hashlib.sha256(raw).hexdigest():raise ValueError(f'Planning asset integrity mismatch: {name}')
            return json.loads(raw)
        if model is None:model=load_asset('collision-model.json')
        if scene is None:scene=load_asset('workcell.json')
        _finite_tree(model);_finite_tree(scene)
        self._model=json.loads(json.dumps(model,allow_nan=False));self._scene=json.loads(json.dumps(scene,allow_nan=False))
        model,scene=self._model,self._scene
        if model.get('schema')!='mirobot-collision-model/v1' or scene.get('schema')!='mirobot-workcell/v1' or not model.get('revision') or not scene.get('revision') or scene.get('model_revision')!=model['revision']:
            raise ValueError('Planning asset schema/revision mismatch')
        self.model_revision=model['revision'];self.scene_revision=scene['revision']
        self.joints=model['definition']['joints'];self.parts=model['parts'];self.M=scene['measured'];self.A=scene['assumed'];self.S=scene['search']
        if self.A.get('product_yaw_deg')!=90 or self.M.get('table_minus_belt_z')!=0 or self.A.get('cycle_start_degrees')!=[0]*6:
            raise ValueError('Unsupported workcell: requires belt-parallel yaw 90, level table/belt, and all-zero cycle start')
        if len(self.joints)!=6 or not self.parts:raise ValueError('Expected six axes and collision geometry')
        self.origins=[]
        for j in self.joints:
            xyz=_vector(j['origin']['xyz'],3,'joint origin');rpy=_vector(j['origin']['rpy'],3,'joint rpy');_vector(j['axis'],3,'joint axis')
            if not _finite(j['limit']['lower']) or not _finite(j['limit']['upper']) or j['limit']['lower']>=j['limit']['upper']:raise ValueError('Invalid joint limits')
            self.origins.append(_transform(xyz*1000,rpy))
        self.axes=[j['axis'] for j in self.joints];self.joint_limits=np.array([[j['limit']['lower'],j['limit']['upper']] for j in self.joints])
        for part in self.parts:
            _vector(part['centre'],3,'part centre');half=_vector(part['half'],3,'part half')
            if np.any(half<=0) or not isinstance(part['group'],int) or part['parent'] not in ('base_link','link1','link2','link3','link4','link5','link6','body','rod'):raise ValueError('Invalid collision part')
        self.bounds=_vector(self.S['motion_radius_bounds'],6,'motion radius bounds')
        step=self.S['max_mesh_motion_per_step']
        if not _finite(step) or not 0<step<=4 or np.any(self.bounds<=0):raise ValueError('Motion sampling must be positive and at most 4 mm')
        for key in ('collision_margin','self_collision_margin','tool_offset','box_wall','box_floor','lift_height','release_object_bottom_above_rim'):
            if not _finite(self.A[key]) or self.A[key]<=0:raise ValueError(f'Invalid assumption {key}')
        if not _finite(scene['base_s']) or not _finite(scene['green_x']):raise ValueError('Invalid workcell coordinates')
        self.conveyor_sign=scene.get('conveyor_x_sign',1)
        if isinstance(self.conveyor_sign,bool) or self.conveyor_sign not in (-1,1):raise ValueError('Invalid conveyor X direction')
        _vector(self.M['box_outer'],3,'box size')
        for size in self.M['products'].values():
            if np.any(_vector(size,3,'product size')<=0):raise ValueError('Invalid product dimensions')
        self.local_centres=np.array([v['centre'] for v in self.parts]);self.part_halves=np.array([v['half'] for v in self.parts]);self.parent_names=[v['parent'] for v in self.parts];self.groups=np.array([v['group'] for v in self.parts])
        self.obstacles=[]
        def obstacle(name,lo,hi):
            lo,hi=np.asarray(lo,dtype=float),np.asarray(hi,dtype=float)
            self.obstacles.append(dict(name=name,centre=(lo+hi)/2,half=(hi-lo)/2))
        M,A=self.M,self.A;gx=scene['green_x'];inner=gx-A['near_rail_width'];far=gx+M['green_width']
        y0,y1=sorted((self.conveyor_sign*(s-scene['base_s']) for s in (0,M['belt_length'])))
        table_start,table_end=sorted((self.conveyor_sign*(s-scene['base_s']) for s in (M['table_ruler_start'],M['table_ruler_end'])))
        obstacle('table',(inner-M['table_width'],table_start,-30),(inner,table_end,0))
        obstacle('belt',(gx,y0,-8),(far,y1,0));obstacle('near_rail',(inner,y0,0),(gx,y1,M['rail_height']))
        obstacle('far_rail',(far,y0,0),(far+M['overall_width']-M['green_width']-A['near_rail_width'],y1,M['rail_height']))
        if not isinstance(scene['boxes'],list) or len(scene['boxes'])!=2:raise ValueError('Expected two product boxes')
        for i,box in enumerate(scene['boxes']):
            x,y=_vector(box['centre'],2,'box centre');sx,sy,H=np.array(M['box_outer'])/np.array([2,2,1]);w=A['box_wall'];f=A['box_floor'];label=f'box_{i}'
            obstacle(label+'_floor',(x-sx,y-sy,0),(x+sx,y+sy,f));obstacle(label+'_x_min',(x-sx,y-sy,f),(x-sx+w,y+sy,H));obstacle(label+'_x_max',(x+sx-w,y-sy,f),(x+sx,y+sy,H))
            obstacle(label+'_y_min',(x-sx+w,y-sy,f),(x+sx-w,y-sy+w,H));obstacle(label+'_y_max',(x-sx+w,y+sy-w,f),(x+sx-w,y+sy,H))
        self.centres=np.array([v['centre'] for v in self.obstacles]);self.halves=np.array([v['half'] for v in self.obstacles]);self.rotations=np.repeat(np.eye(3)[None],len(self.obstacles),axis=0)
        self.algorithm=dict(name='vertical-tool-analytic-ik-finite-relays/v1',collision='conservative part OBB SAT, environment and non-adjacent mechanical groups',interpolation='linear joints, weighted motion-radius sampling',optimality='finite candidates only; no completeness or global-optimum guarantee',support_contact='payload may touch table/belt only; all other environment clearance retained',min_clearance='environment separating-axis lower bound in mm, intentional payload support excluded',attachment='assumed at lift; no grasp confirmation',scope='single isolated item on a stopped belt; other belt items not modelled',unmodelled=A['unmodelled'])
        if scene.get('full_six_axis_ik'):self.algorithm.update(name='six-axis-pose-ik-cartesian-contact/v2',interpolation='Cartesian contact legs at <=3 mm; joint segments sampled by motion radius')
        self.limits=dict(max_checked_states=MAX_STATES,max_edges=MAX_EDGES,max_mesh_motion_per_step_mm=step,motion_radius_bounds_mm=self.bounds.tolist(),collision_margin_mm=A['collision_margin'],self_collision_margin_mm=A['self_collision_margin'])

    @property
    def scene(self):return json.loads(json.dumps(self._scene))

    @property
    def model(self):return json.loads(json.dumps(self._model))

    def _product(self,value):
        if value is None:return None
        if isinstance(value,str):
            if value not in self.M['products']:raise ValueError('Unknown product')
            return np.array(self.M['products'][value],dtype=float)
        result=_vector(value,3,'product dimensions')
        if np.any(result<=0):raise ValueError('Invalid product dimensions')
        return result

    def _fk(self,q,passive=True):
        q=_vector(q,6,'joint angles');frames={'base_link':np.eye(4)};T=np.eye(4)
        for i,(O,a,t) in enumerate(zip(self.origins,self.axes,q)):
            R=np.eye(4);R[:3,:3]=_rotation(a,t);T=T@O@R;frames[f'link{i+1}']=T
        if passive:
            j2=self._model['j2'];rear=np.array(j2['rearInFrame'])*1000;front_local=np.r_[np.array(j2['frontInUpper'])*1000,1]
            R=np.eye(4);R[:3,:3]=_rotation(self.axes[1],q[1]);front=(self.origins[1]@R@front_local)[:3]
            direction=front-rear;direction/=np.linalg.norm(direction)
            normal=np.array(j2['hingeNormalInFrame']);normal/=np.linalg.norm(normal)
            cross=np.cross(direction,normal);cross/=np.linalg.norm(cross)
            B=np.eye(4);B[:3,:3]=np.column_stack((direction,normal,cross));B[:3,3]=rear;R=B.copy();R[:3,3]=front
            frames['body']=frames['link1']@B;frames['rod']=frames['link1']@R
        return frames

    def fk(self,q):return {name:T.tolist() for name,T in self._fk(q).items()}

    def _tcp(self,q):
        T=self._fk(q,False)['link6'];return T[:3,3]+T[:3,2]*self.A['tool_offset']

    def tcp(self,q):return self._tcp(q).tolist()

    def _analytic_ik(self,point,reference=ZERO):
        point=_vector(point,3,'IK point');reference=_vector(reference,6,'joint angles')
        x,y,z=point;rad=math.hypot(x,y);phi=math.atan2(y,x);L1=108.;L2=math.hypot(20.,168.75);delta=math.atan2(168.75,20.);solutions=[]
        for sign in (1,-1):
            q1=phi if sign==1 else phi+math.pi
            for turn in (-2*math.pi,0,2*math.pi):
                a=q1+turn
                if not self.joint_limits[0,0]<=a<=self.joint_limits[0,1]:continue
                d=sign*rad-29.687;h=z+self.A['tool_offset']-127.;c=(d*d+h*h-L1*L1-L2*L2)/(2*L1*L2)
                if abs(c)>1+1e-10:continue
                angle=math.acos(max(-1,min(1,c)))
                for gamma in (angle,-angle):
                    b=math.atan2(d,h)-math.atan2(L2*math.sin(gamma),L1+L2*math.cos(gamma));c3=gamma-delta
                    for wrist in (-2*math.pi,0,2*math.pi):
                        q=np.array([a,b,c3,0,-b-c3,math.radians(self.A['product_yaw_deg'])-a+wrist])
                        if np.any(q<self.joint_limits[:,0]-1e-10) or np.any(q>self.joint_limits[:,1]+1e-10):continue
                        if np.linalg.norm(self._tcp(q)-point)>.02:continue
                        if not any(np.max(np.abs(q-v))<1e-8 for v in solutions):solutions.append(q)
        return sorted(solutions,key=lambda q:float(np.abs(q-reference).sum()))

    def _ik_pose(self,target,reference=ZERO,extra=()):
        reference=_vector(reference,6,'joint angles');starts=[reference,*extra,ZERO,self.joint_limits.mean(axis=1)]
        starts.extend(np.array([reference[0],.45,-.9,roll,-.5,reference[5]]) for roll in (-2.8,-1.5,1.5,2.4))
        return solve_six_axis_pose(lambda q:self._fk(q,False)['link6'],self.joint_limits,target,starts)

    def ik_pose(self,target,reference=None):return [q.tolist() for q in self._ik_pose(target,ZERO if reference is None else reference)]

    def _ik(self,point,reference=ZERO,explore=False):
        analytic=self._analytic_ik(point,reference)
        if not self._scene.get('full_six_axis_ik') or (analytic and not explore):return analytic
        target=self._fk([0,0,0,0,0,math.radians(self.A['product_yaw_deg'])],False)['link6'];target[:3,3]=np.asarray(point)-target[:3,2]*self.A['tool_offset']
        extra=self._ik_pose(target,reference,analytic);all_solutions=list(analytic)
        for q in extra:
            if not any(np.linalg.norm(q-old)<.001 for old in all_solutions):all_solutions.append(q)
        return sorted(all_solutions,key=lambda q:float(np.abs(q-reference).sum()))

    def ik(self,point,reference=None):return [q.tolist() for q in self._ik(point,ZERO if reference is None else reference)]

    def _boxes(self,q,load=None):
        frames=self._fk(q);matrices=np.array([frames[name] for name in self.parent_names])
        c=np.einsum('nij,nj->ni',matrices[:,:3,:3],self.local_centres)+matrices[:,:3,3];r=matrices[:,:3,:3];h=self.part_halves;names=[p['name'] for p in self.parts];groups=self.groups
        if load is not None:
            T=frames['link6'];centre=T[:3,3]+T[:3,2]*(self.A['tool_offset']+load[2]/2)
            c=np.vstack((c,centre));r=np.concatenate((r,T[None,:3,:3]));h=np.vstack((h,load/2));names=names+['carried_object'];groups=np.r_[groups,5]
        return c,r,h,names,groups

    def boxes(self,q,product=None):
        c,r,h,names,groups=self._boxes(q,self._product(product))
        return [dict(name=name,parent=self.parent_names[i] if i<len(self.parent_names) else 'link6',group=int(groups[i]),centre=c[i].tolist(),rotation=r[i].tolist(),half=h[i].tolist()) for i,name in enumerate(names)]

    def state(self,q,product=None):return _Context(self).state(q,self._product(product))

    def _route(self,ctx,start,point,load=None,bridge=True):
        best=None;reasons=[]
        candidates=self._ik(point,start)
        if not candidates:return dict(reason='No joint-limit-compliant pose found by the bounded IK search')
        for q in candidates[:4]:
            e=ctx.edge(start,q,load)
            if 'path' in e and (best is None or e['joint_travel']<best['joint_travel']):best=dict(**e,end=q,via=[])
            if 'reason' in e:reasons.append(e['reason'])
        if best is None and self._scene.get('full_six_axis_ik'):
            for q in self._ik(point,start,True)[:8]:
                e=ctx.edge(start,q,load)
                if 'path' in e and (best is None or e['joint_travel']<best['joint_travel']):best=dict(**e,end=q,via=[])
                if 'reason' in e:reasons.append(e['reason'])
        if best is not None:return best
        if not bridge:return dict(reason=reasons[0] if reasons else 'IK or pose collision')
        a=self._tcp(start);phi=(math.atan2(a[1],a[0])+math.atan2(point[1],point[0]))/2
        relays=[(180*math.cos(phi),180*math.sin(phi),z) for z in (160,200)]+[(180,0,160),(140,0,200)]
        for via in relays:
            mid=next((q for q in self._ik(via,start) if ctx.state(q,load)['valid']),None)
            if mid is None:continue
            first=ctx.edge(start,mid,load)
            if 'path' not in first:continue
            for q in self._ik(point,mid)[:3]:
                second=ctx.edge(mid,q,load)
                if 'path' not in second:continue
                travel=first['joint_travel']+second['joint_travel']
                if best is None or travel<best['joint_travel']:
                    best=dict(min_clearance=min(first['min_clearance'],second['min_clearance']),joint_travel=travel,samples=first['samples']+second['samples'],path=first['path']+second['path'],end=q,via=[list(via)])
        return best if best is not None else dict(reason=reasons[0] if reasons else 'No joint-limit-compliant pose found by the bounded IK search')

    def _vertical_route(self,ctx,start,point,load=None):
        origin=self._tcp(start);point=np.asarray(point);steps=max(1,math.ceil(np.linalg.norm(point-origin)/3));q=start;minimum=math.inf;travel=0.;path=[]
        for step in range(1,steps+1):
            target=origin+(point-origin)*step/steps;result=None
            for candidate in self._ik(target,q):
                edge=ctx.edge(q,candidate,load)
                if 'path' in edge:result=dict(**edge,end=candidate);break
            if result is None:return dict(reason='Cartesian approach/retreat has no verified collision-free IK continuation')
            path.extend(result['path'][1:] if path else result['path']);minimum=min(minimum,result['min_clearance']);travel+=result['joint_travel'];q=result['end']
        return dict(path=path,end=q,via=[],samples=len(path),min_clearance=minimum,joint_travel=travel)

    def plan(self,request):
        scene,M,A=self._scene,self.M,self.A
        base=dict(schema='mirobot-plan/v1',scene_revision=self.scene_revision,model_revision=self.model_revision,request=None,success=False,physical_approval=False,hardware_commands=0,stages=[],algorithm=json.loads(json.dumps(self.algorithm)),limits=json.loads(json.dumps(self.limits)))
        ctx=None;stage='validation'
        def failure(reason):return dict(**base,failed_stage=stage,reason=reason,checked_states=ctx.checks if ctx else 0)
        if not isinstance(request,dict):return failure('Request must be an object')
        if any(k not in ('product','ruler_s','belt_inset','scene_revision','model_revision','motion') for k in request):return failure('Unknown request field; only product, pickup coordinates and physical motion settings may be planned')
        if not isinstance(request.get('product'),str) or request['product'] not in M['products'] or not _finite(request.get('ruler_s')) or not _finite(request.get('belt_inset')):return failure('Known product and finite numeric ruler_s/belt_inset are required')
        base['request']=dict(product=request['product'],ruler_s=float(request['ruler_s']),belt_inset=float(request['belt_inset']))
        if 'motion' in request:
            try:base['request']['motion']=validate_motion(request['motion'],allow_missing=True)
            except ValueError as error:return failure(str(error))
        if ('scene_revision' in request and request['scene_revision']!=self.scene_revision) or ('model_revision' in request and request['model_revision']!=self.model_revision):return failure('Stale scene or model revision')
        load=self._product(request['product']);x=scene['green_x']+request['belt_inset'];y=self.conveyor_sign*(request['ruler_s']-scene['base_s']);far=scene['green_x']+M['green_width']
        y0,y1=sorted((self.conveyor_sign*(s-scene['base_s']) for s in (0,M['belt_length'])))
        if x-load[1]/2<scene['green_x']-EPS or x+load[1]/2>far+EPS or y-load[0]/2<y0-EPS or y+load[0]/2>y1+EPS:return failure('Product footprint is outside the green belt')
        target=next((b for b in scene['boxes'] if b['id']==request['product']),None)
        if target is None:return failure('Product has no destination box')
        bx,by=target['centre'];h=load[2];lift=A['lift_height'];release=M['box_outer'][2]+h+A['release_object_bottom_above_rim']
        stages=[('approach',[x,y,h+45],None),('descend_to_pick',[x,y,h],None),('lift',[x,y,lift],load),('carry',[bx,by,lift],load),('release_position',[bx,by,release],load),('retreat',[bx,by,lift],None),('return',[198.43653,0,205.00062],None)]
        ctx=_Context(self);q=ZERO.copy();minimum=math.inf;joint_travel=0.;length=0.;samples=0;relays=0;replay=[]
        def append(name,out,carrying):
            nonlocal joint_travel,length,samples,minimum,relays
            replay.append(dict(name=name,carrying=carrying,angles_rad=out['path'],via=out.get('via',[])))
            joint_travel+=out['joint_travel'];samples+=out['samples'];minimum=min(minimum,out['min_clearance']);relays+=len(out.get('via',[]))
            points=np.array([self._tcp(v) for v in out['path']])
            length+=float(np.linalg.norm(np.diff(points,axis=0),axis=1).sum())
        try:
            for name,point,payload in stages:
                stage=name;out=self._vertical_route(ctx,q,point,payload) if scene.get('full_six_axis_ik') and name in ('descend_to_pick','lift','release_position','retreat') else self._route(ctx,q,point,payload,name in ('carry','return','approach'))
                if 'path' not in out:return failure(out['reason'])
                append(name,out,payload is not None);q=out['end']
            stage='restore_home_joint_pose';end=ctx.edge(q,ZERO)
            if 'path' not in end:return failure(end['reason'])
            append(stage,end,False)
            result=dict(base,success=True,stages=replay,pick_mm=[float(x),float(y),float(h)],target_mm=[bx,by,float(release)],tcp_path_mm=length,joint_travel=joint_travel,min_clearance=minimum,samples=samples,relays=relays,checked_states=ctx.checks)
            if 'motion' in base['request']:
                if any(base['request']['motion'].get(k) is None for k in ('arm_speed_deg_s','arm_accel_deg_s2','suction_delay_s','release_delay_s')):result['timing_status']='missing_parameters'
                else:
                    timing_ctx=_Context(self)
                    try:result['timing']=timing_summary(result,base['request']['motion'],dict(check=lambda q,s:timing_ctx.state(q,self._product(base['request']['product']) if s['carrying'] else None),tcp=self.tcp,pose=lambda q:self.fk(q)['link6'],motionRadiusBounds=self.bounds.tolist(),maxStepMm=self.S['max_mesh_motion_per_step']/2))
                    except ValueError as error:result.update(timing_status='timing_rejected',timing_error=str(error))
            return result
        except _SearchLimit as error:return failure(str(error))
