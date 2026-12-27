"""Rilevatore YOLOX (ONNX) su CPU."""
import os
# onnxruntime manda dati d'uso a Microsoft se non glielo si vieta prima di caricarlo
os.environ['ORT_DISABLE_TELEMETRY'] = '1'
import numpy as np,cv2,onnxruntime as ort
COCO={0:'persona',1:'bici',2:'auto',3:'moto',5:'bus',7:'camion',14:'uccello',15:'gatto',16:'cane'}
class Det:
    def __init__(s,path,th,colori='rgb'):
        o=ort.SessionOptions();o.intra_op_num_threads=th;o.inter_op_num_threads=1
        o.add_session_config_entry('session.intra_op.allow_spinning','0')
        s.n=ort.InferenceSession(path,o,providers=['CPUExecutionProvider']);i=s.n.get_inputs()[0]
        s.name=i.name;s.sz=i.shape[2]
        if not isinstance(s.sz,int):raise ValueError('il modello deve avere un ingresso di misura fissa')
        # i modelli di opencv_zoo vogliono RGB, quelli originali di YOLOX BGR
        if colori not in('rgb','bgr'):raise ValueError('modello_colori: rgb o bgr')
        s.rgb=colori=='rgb'
        g=[];st=[]
        for k in(8,16,32):
            m=s.sz//k;yv,xv=np.meshgrid(np.arange(m),np.arange(m),indexing='ij')
            g.append(np.stack((xv,yv),2).reshape(-1,2));st.append(np.full((m*m,1),k))
        s.g=np.concatenate(g);s.s=np.concatenate(st)
    def __call__(s,im,conf=.25):
        h,w=im.shape[:2];r=min(s.sz/h,s.sz/w);q=np.full((s.sz,s.sz,3),114,np.uint8)
        q[:int(h*r),:int(w*r)]=cv2.resize(im,(int(w*r),int(h*r)))
        if s.rgb:q=q[:,:,::-1]
        x=np.ascontiguousarray(q.transpose(2,0,1)[None],np.float32)
        o=s.n.run(None,{s.name:x})[0][0]
        xy=(o[:,:2]+s.g)*s.s;wh=np.exp(np.minimum(o[:,2:4],10))*s.s
        P=o[:,4:5]*o[:,5:];c=P.argmax(1);p=P.max(1);k=p>conf
        if not k.any():return []
        b=np.concatenate((xy-wh/2,wh),1)[k]/r;c=c[k];p=p[k]
        j=cv2.dnn.NMSBoxesBatched(b.tolist(),p.tolist(),c.tolist(),conf,.45)
        return [(COCO.get(int(c[i]),f'altro{c[i]}'),round(float(p[i]),2),[int(v) for v in b[i]]) for i in np.array(j).flatten()]
    def controlla(s):
        """Verifica che il modello abbia ingresso e uscita di YOLOX."""
        i=s.n.get_inputs()[0]
        if i.type!='tensor(float)' or list(i.shape[1:])!=[3,s.sz,s.sz]:raise ValueError(f'ingresso {i.type} {i.shape}: serve float [1,3,N,N]')
        o=s.n.run(None,{s.name:np.zeros((1,3,s.sz,s.sz),np.float32)})[0]
        if o.ndim!=3 or o.shape[1]!=len(s.g) or o.shape[2]<6:raise ValueError(f'uscita {o.shape}: serve quella grezza di YOLOX [1,{len(s.g)},5+classi]')
