"""C1 joint curves and conservative timing bounds; no hardware operations.

Mirrors dist/continuous-motion.js in the Mirobot viewer. Acceleration is
bounded, but its derivative (jerk) and the controller profile are unidentified.
"""
import math

RAD_TO_DEG=180/math.pi
MAX_DS=15/8
MAX_DDS=10/math.sqrt(3)

def _endpoint(h0,h1,d0,d1):
    m=((2*h0+h1)*d0-h0*d1)/(h0+h1)
    if m*d0<=0:m=0.
    elif d0*d1<=0 and abs(m)>3*abs(d0):m=3*d0
    return m

def _bounds(c,h):
    a,b,d,_=c;points=[0.,1.]
    if abs(a)>1e-18:
        u=-b/(3*a)
        if 0<u<1:points.append(u)
    return [max(abs((3*a*u*u+2*b*u+d)/h) for u in points),max(abs(2*b),abs(6*a+2*b))/(h*h)]

def create_continuous_curve(path,speed,accel,speed_limits):
    points=[]
    for q in path:
        if len(q)!=6 or not all(math.isfinite(v) for v in q):raise ValueError('連續軌跡需要有效六軸角度。')
        q=list(q)
        if not points or math.dist(q,points[-1])>1e-12:points.append(q)
    if len(points)<2:return None
    knots=[0.]
    for a,b in zip(points,points[1:]):knots.append(knots[-1]+math.dist(a,b))
    length=knots[-1];knots=[v/length for v in knots]
    h=[b-a for a,b in zip(knots,knots[1:])]
    slopes=[[(b[j]-a[j])/h[i] for j in range(6)] for i,(a,b) in enumerate(zip(points,points[1:]))]
    tangents=[[0.]*6 for _ in points]
    for j in range(6):
        if len(points)==2:
            tangents[0][j]=tangents[1][j]=slopes[0][j];continue
        tangents[0][j]=_endpoint(h[0],h[1],slopes[0][j],slopes[1][j])
        k=len(h)-1;tangents[-1][j]=_endpoint(h[k],h[k-1],slopes[k][j],slopes[k-1][j])
        for i in range(1,len(points)-1):
            before,after=slopes[i-1][j],slopes[i][j]
            if before*after>0:
                w1,w2=2*h[i]+h[i-1],h[i]+2*h[i-1]
                tangents[i][j]=(w1+w2)/(w1/before+w2/after)
    pieces=[]
    for i,width in enumerate(h):
        coefficients=[]
        for j,p in enumerate(points[i]):
            next_point=points[i+1][j];left=width*tangents[i][j];right=width*tangents[i+1][j]
            coefficients.append([2*(p-next_point)+left+right,3*(next_point-p)-2*left-right,left,p])
        pieces.append(dict(start=knots[i],end=knots[i+1],coefficients=coefficients,bounds=[_bounds(c,width) for c in coefficients]))
    duration=0.
    for j in range(6):
        first=max(p['bounds'][j][0] for p in pieces);second=max(p['bounds'][j][1] for p in pieces)
        duration=max(duration,MAX_DS*first*RAD_TO_DEG/min(speed,speed_limits[j]),math.sqrt((MAX_DS*MAX_DS*second+MAX_DDS*first)*RAD_TO_DEG/accel))
    return dict(points=points,knots=knots,pieces=pieces,duration_s=duration*(1+1e-10))

def sample_continuous_curve(curve,s):
    s=max(0.,min(1.,s));low=0;high=len(curve['pieces'])-1
    while low<high:
        mid=(low+high)//2
        if curve['pieces'][mid]['end']<=s:low=mid+1
        else:high=mid
    p=curve['pieces'][low];h=p['end']-p['start'];u=(s-p['start'])/h
    angles=[((a*u+b)*u+c)*u+d for a,b,c,d in p['coefficients']]
    if s in (0,1):angles=curve['points'][0 if s==0 else -1][:]
    return dict(angles=angles,first=[(3*a*u*u+2*b*u+c)/h for a,b,c,d in p['coefficients']],second=[(6*a*u+2*b)/(h*h) for a,b,c,d in p['coefficients']])

def sample_continuous_time(curve,seconds):
    duration=curve['duration_s'];u=max(0.,min(1.,seconds/duration))
    s=u*u*u*(10+u*(-15+6*u));ds=30*u*u*(1-u)*(1-u)/duration;dds=60*u*(1-u)*(1-2*u)/(duration*duration)
    q=sample_continuous_curve(curve,s)
    return dict(angles=q['angles'],velocities_rad_s=[v*ds for v in q['first']],accelerations_rad_s2=[second*ds*ds+first*dds for first,second in zip(q['first'],q['second'])])

def verify_continuous_curve(curve,stage,validation):
    if validation is None:return dict(status='unverified')
    check=validation['check'];tcp=validation['tcp'];radii=validation['motionRadiusBounds'];step=validation['maxStepMm'];tolerance=validation.get('toleranceMm',.05)
    if not callable(check) or not callable(tcp) or len(radii)!=6 or not all(math.isfinite(v) and v>0 for v in radii) or not math.isfinite(step) or not 0<step<=4:raise ValueError('連續軌跡缺少模型驗證設定。')
    origin=tcp(curve['points'][0]);end=tcp(curve['points'][-1]);axis=[b-a for a,b in zip(origin,end)];length2=sum(v*v for v in axis)
    pose=validation.get('pose');rotation=pose(curve['points'][0]) if pose else None
    checked=0;minimum=math.inf;deviation=0.;orientation=0.
    for piece in curve['pieces']:
        bound=sum(b[0]*r for b,r in zip(piece['bounds'],radii))*(piece['end']-piece['start'])
        count=max(4,math.ceil(bound/step))
        for i in range(count+1):
            checked+=1
            if checked>25000:raise ValueError('連續軌跡驗證超過取樣上限。')
            q=sample_continuous_curve(curve,piece['start']+(piece['end']-piece['start'])*i/count)['angles']
            state=check(q,stage)
            if not state.get('valid'):raise ValueError('連續軌跡碰撞／關節檢查未通過：'+state.get('reason',stage['name']))
            minimum=min(minimum,state['min_clearance']);offset=[v-o for v,o in zip(tcp(q),origin)]
            along=max(0.,min(1.,sum(v*a for v,a in zip(offset,axis))/length2)) if length2 else 0.
            deviation=max(deviation,math.sqrt(sum((v-along*a)**2 for v,a in zip(offset,axis))))
            if deviation>tolerance:raise ValueError(f'連續軌跡偏離垂直線超過 {tolerance} mm，請重新規劃。')
            if pose:
                current=pose(q);trace=sum(rotation[r][c]*current[r][c] for r in range(3) for c in range(3))
                orientation=max(orientation,math.degrees(math.acos(max(-1.,min(1.,(trace-1)/2)))))
                if orientation>.05:raise ValueError('連續軌跡工具姿態偏差超過 0.05°，請重新規劃。')
    return dict(status='sampled',checked_states=checked,min_clearance_mm=minimum,max_cartesian_deviation_mm=deviation,max_orientation_deviation_deg=orientation,max_mesh_motion_per_step_mm=step)
