"""URDF-based multistart six-joint full-pose IK. Bounded, not complete search."""
import math
import numpy as np

def _log(target,current):
    R=target[:3,:3]@current[:3,:3].T;c=float(np.clip((np.trace(R)-1)/2,-1,1));angle=math.acos(c);v=np.array([R[2,1]-R[1,2],R[0,2]-R[2,0],R[1,0]-R[0,1]])
    if angle<1e-6:return v/2
    if math.pi-angle<1e-4:
        axis=np.sqrt(np.maximum(0,(np.diag(R)+1)/2));major=int(np.argmax(axis))
        for i in range(3):
            if i!=major and R[major,i]+R[i,major]<0:axis[i]*=-1
        return axis/(np.linalg.norm(axis) or 1)*angle
    return v*angle/(2*math.sin(angle))

def solve_six_axis_pose(fk,limits,target,seeds,iterations=90,max_solutions=8):
    target=np.asarray(target,dtype=float)
    if target.shape!=(4,4) or not np.isfinite(target).all():raise ValueError('Target pose must be a finite 4x4 matrix')
    R=target[:3,:3]
    if np.max(np.abs(R@R.T-np.eye(3)))>1e-5 or abs(np.linalg.det(R)-1)>1e-5 or np.max(np.abs(target[3]-[0,0,0,1]))>1e-8:raise ValueError('Target must be a rigid transform')
    def error(T):return np.r_[target[:3,3]-T[:3,3],_log(target,T)*80]
    result=[]
    for seed in seeds:
        seed=np.asarray(seed,dtype=float)
        if seed.shape!=(6,) or not np.isfinite(seed).all():raise ValueError('IK seed must contain six finite angles')
        q=np.clip(seed,limits[:,0],limits[:,1]);damping=.3
        for _ in range(iterations):
            T=fk(q);e=error(T)
            if np.linalg.norm(e[:3])<.015 and np.linalg.norm(e[3:])/80<.0001:
                if not any(np.linalg.norm(q-old)<.001 for old in result):result.append(q.copy())
                break
            columns=[]
            for j in range(6):
                plus=q.copy();plus[j]+=1e-5;P=fk(plus);columns.append(np.r_[(P[:3,3]-T[:3,3])/1e-5,_log(P,T)*80/1e-5])
            J=np.column_stack(columns)
            try:delta=np.linalg.solve(J.T@J+np.eye(6)*damping*damping,J.T@e)
            except np.linalg.LinAlgError:break
            scale=min(1,.3/np.max(np.abs(delta)));accepted=False
            for fraction in (1,.5,.25,.1):
                candidate=np.clip(q+delta*scale*fraction,limits[:,0],limits[:,1])
                if np.linalg.norm(error(fk(candidate)))<np.linalg.norm(e):q=candidate;damping=max(.03,damping*.7);accepted=True;break
            if not accepted:
                damping*=4
                if damping>1000:break
        if len(result)>=max_solutions:break
    return result
