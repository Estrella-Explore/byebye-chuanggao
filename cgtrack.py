import json,math,random,datetime,bisect
R=6371000.0
def hv(lo1,la1,lo2,la2):
    p1,p2=math.radians(la1),math.radians(la2)
    dp=math.radians(la2-la1);dl=math.radians(lo2-lo1)
    a=math.sin(dp/2)**2+math.cos(p1)*math.cos(p2)*math.sin(dl/2)**2
    return 2*R*math.asin(math.sqrt(a))
Q=[(110.017809,18.400825),(110.018349,18.398906),(110.016862,18.398463),(110.01632,18.400423)]
CLO=sum(p[0] for p in Q)/4; CLA=sum(p[1] for p in Q)/4
def m2deg(mlo,mla): return (mlo/(111320.0*math.cos(math.radians(CLA))), mla/110574.0)
def ring(n=720,straight=84.39,rad=36.5):
    L=straight; pts=[]
    def add(x,y):
        dl,da=m2deg(x,y); pts.append((CLO+dl,CLA+da))
    q=n//4
    for k in range(q): add(-L/2+L*k/q, rad)
    for k in range(q):
        t=math.pi/2-math.pi*k/q; add(L/2+rad*math.cos(t), rad*math.sin(t))
    for k in range(q): add(L/2-L*k/q, -rad)
    for k in range(q):
        t=-math.pi/2-math.pi*k/q; add(-L/2+rad*math.cos(t), rad*math.sin(t))
    return pts
def cumdist(pts):
    d=[0.0]
    for i in range(1,len(pts)): d.append(d[-1]+hv(pts[i-1][0],pts[i-1][1],pts[i][0],pts[i][1]))
    return d
def point_at(pts,d,target):
    i=bisect.bisect_left(d,target)
    if i<=0: return pts[0]
    if i>=len(pts): return pts[-1]
    a,b=pts[i-1],pts[i]; seg=d[i]-d[i-1]
    f=0.0 if seg<=0 else (target-d[i-1])/seg
    return (a[0]+(b[0]-a[0])*f, a[1]+(b[1]-a[1])*f)
def build(xh,name,sport_id,begin_dt,target_m=2060.0,pace=340.0,rng=None,
          route_name="滨海田径场",route_id="91",sample_s=2,phone_version=None):
    rng=rng or random.Random()
    if phone_version is None:
        import device
        phone_version=device.phone_version(device.pick())
    base=ring(); bd=cumdist(base); lap_m=bd[-1]
    # 逐圈拼到 target_m
    route=[]; turns=math.ceil(target_m/lap_m)+1
    for lp in range(turns):
        jlo=rng.uniform(-0.9,0.9)/(111320.0*math.cos(math.radians(CLA)))
        jla=rng.uniform(-0.9,0.9)/110574.0
        route.extend([(p[0]+jlo,p[1]+jla) for p in base])
    d=cumdist(route)
    # 截断到 target_m
    idx=bisect.bisect_left(d,target_m)
    route=route[:idx+1]; d=d[:idx+1]
    total_m=d[-1]
    dur=total_m/1000.0*pace
    # 时间轴（等距采样 2s）
    V=max(2,int(round(dur/sample_s)))
    start_ms=int(begin_dt.timestamp()*1000)
    coord=[]
    for k in range(V):
        frac=k/max(1,V-1)
        tsec=frac*dur
        tgt=frac*total_m
        lo,la=point_at(route,d,tgt)
        seg=0.0; spd=0.0
        if k>0:
            pc=coord[k-1]; seg=hv(float(pc["o"]),float(pc["a"]),lo,la)
            dtsec=max(1e-6,tsec-(int(pc["t"])-start_ms)/1000.0)
            spd=seg/dtsec*3.6
        coord.append({"a":"%.6f"%la,"o":"%.6f"%lo,"t":str(start_ms+int(tsec*1000)),
                      "s":"%.6f"%spd,"ac":"30.000000" if k==0 else "5.000000",
                      "d":"%.6f"%seg,"da":"%.6f"%tgt,"st":0,"sta":0,"v":1})
    # pace / minuteSpeed
    pace_list=[]; nk=1; lt=0.0
    for k in range(1,len(coord)):
        dk=float(coord[k]["da"]); tk=(int(coord[k]["t"])-start_ms)/1000.0
        while nk<=int(total_m//1000) and dk>=nk*1000.0:
            sec=tk-lt; pace_list.append({"km":str(nk),"t":"%02d'%02d''"%(int(sec)//60,int(sec)%60)})
            lt=tk; nk+=1
    minute=[]
    for mn in range(1,int(dur//60)+2):
        lo_s=(mn-1)*60.0; hi_s=min(mn*60.0,dur)
        def dist_at(tt):
            i=int(round(tt/dur*(V-1))); i=max(0,min(V-1,i))
            return float(coord[i]["da"])
        minute.append({"min":str(mn),"v":"%.6f"%((dist_at(hi_s)-dist_at(lo_s))/1000.0*60.0)})
    end_dt=begin_dt+datetime.timedelta(seconds=dur)
    steps=int(round(dur*2.7)); spm=steps/(dur/60.0)
    js={"xh":xh,"sportId":sport_id,"currentDate":begin_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "calorie":"%.1f"%(total_m/1000.0*rng.uniform(62,68)),
        "odometer":"%.2f"%(total_m/1000.0),"avgSpeed":"%.1f"%(total_m/dur*3.6),
        "activeTime":"%02d:%02d:%02d"%(int(dur)//3600,(int(dur)%3600)//60,int(dur)%60),
        "beganPoint":"%.6f|%.6f"%(float(coord[0]["a"]),float(coord[0]["o"])),
        "endPoint":"%.6f|%.6f"%(float(coord[-1]["a"]),float(coord[-1]["o"])),
        "isValid":0,"isValidReason":"","planRouteName":route_name,"modementMode":"2",
        "routePolylineBh":"","endTime":end_dt.strftime("%Y-%m-%d %H:%M:%S"),
        "beginTime":begin_dt.strftime("%Y-%m-%d %H:%M:%S"),"routeId":route_id,
        "phoneVersion":phone_version,
        "alreadyPassPoint":"","name":name,"stepCount":steps,
        "pace":pace_list,"avgPace":"%02d'%02d''"%(int(dur/total_m*1000)//60,int(dur/total_m*1000)%60),
        "lastOdometerTime":"00:00:%02d"%rng.randint(3,9),
        "minuteSpeed":minute,"maxSpeedPerHour":"%.2f"%max(float(c["s"]) for c in coord),
        "minSpeedPerHour":"0.00","stepMinute":"%.2f"%spm,
        "alreadyPassPointResult":"","needPassPointCount":"0",
        "randomPointStr":[],"virtualGps":str(len(coord)),"coordinate":coord}
    return js,total_m,dur,lap_m,steps
if __name__=="__main__":
    # 自测入口：身份从 config.json 读（没有就用占位值）
    import os
    _cf=os.path.join(os.path.dirname(os.path.abspath(__file__)),"config.json")
    _c={}
    if os.path.exists(_cf):
        try: _c=json.load(open(_cf,encoding="utf-8"))
        except Exception: pass
    js,tm,dur,lap,st=build(_c.get("xh","XH"),_c.get("name","NAME"),"SPORTID",
                           datetime.datetime.now()-datetime.timedelta(minutes=12))
    print("lap=%.1f total=%.1f dur=%.0fs=%.1fmin pts=%d odo=%s avgSpeed=%s 步频=%.1f pace=%s phoneVersion=%s"%(
        lap,tm,dur,dur/60,len(js["coordinate"]),js["odometer"],js["avgSpeed"],st/(dur/60),js["avgPace"],
        js["phoneVersion"]))
