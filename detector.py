"""YOLOX (ONNX) detector on CPU."""
import os,re
# onnxruntime sends usage data to Microsoft unless told not to before it is imported
os.environ['ORT_DISABLE_TELEMETRY'] = '1'
import numpy as np,cv2,onnxruntime as ort
COCO={0:'person',1:'bike',2:'car',3:'motorbike',5:'bus',7:'truck',14:'bird',15:'cat',16:'dog'}
def fields(b):
    """The fields of a protobuf message, the format of .onnx files: (number, start, start of the content, end)."""
    def number(i):
        v=k=0
        while True:
            c=b[i];v|=(c&127)<<k;i+=1;k+=7
            if c<128:return v,i
    i=0
    while i<len(b):
        a=i;t,i=number(i);k=t&7
        if k==0:n,i=number(i);yield t>>3,a,i,i;continue
        if k==2:n,i=number(i)
        elif k in(1,5):n=8 if k==1 else 4
        else:raise ValueError('not an .onnx file')
        yield t>>3,a,i,i+n;i+=n
def free_size(b):
    """Lets the model take any height and width, so that no time goes into analysing grey bars.
    Returns (model, side), or None if the model does not declare its shapes in the usual way."""
    size=lambda n:b'\x0a\x03\x08'+bytes([n&127|128,n>>7])      # a dimension of 128 to 16383, as it is written in the file
    name=lambda c:b'\x0a\x03\x12\x01'+c                       # a dimension with a name instead: same length
    g=[f for f in fields(b) if f[0]==7]                      # the graph
    if len(g)!=1:return None
    _,g0,g1,g2=g[0];G=b[g1:g2];out=[];z=None
    for f,a,c,e in fields(G):
        x=G[a:e]
        if f==13:continue                                    # sizes of the inner steps, true only for the original side
        if f==11 and not z:                                  # input: 1,3,side,side
            m=re.search(rb'(\x0a\x02\x08\x01\x0a\x02\x08\x03)(\x0a\x03\x08([\x80-\xff])([\x01-\x7f]))\2$',x,re.S)
            if not m:return None
            z=m[3][0]&127|m[4][0]<<7;x=x[:m.start()]+m[1]+name(b'h')+name(b'w')
        if f==12:                                            # output: 1,cells,5+classes
            if not z or z%32:return None
            n=sum((z//k)**2 for k in(8,16,32))
            if not 128<=n<16384 or x.count(size(n))!=1:return None
            x=x.replace(size(n),name(b'n'))
        out.append(x)
    G=b''.join(out);n=len(G);v=b''
    while n>127:v+=bytes([n&127|128]);n>>=7
    return b[:g0]+b'\x3a'+v+bytes([n])+G+b[g2:],z
class Det:
    def __init__(s,path,th,colors='rgb'):
        o=ort.SessionOptions();o.intra_op_num_threads=th;o.inter_op_num_threads=1
        o.add_session_config_entry('session.intra_op.allow_spinning','0')
        if colors not in('rgb','bgr'):raise ValueError('model_colors: rgb or bgr')
        # opencv_zoo models expect RGB, the original YOLOX ones BGR
        s.rgb=colors=='rgb';s.grids={};s.free=False
        try:
            with open(path,'rb') as f:m=free_size(f.read())
        except(ValueError,IndexError):m=None
        if m:
            try:
                s.n=ort.InferenceSession(m[0],o,providers=['CPUExecutionProvider']);s.name=s.n.get_inputs()[0].name;s.sz=m[1]
                h=s.sz//64*32;s.free=s.n.run(None,{s.name:np.zeros((1,3,h,s.sz),np.float32)})[0].shape[1]==len(s.grid(h,s.sz)[0])
            except Exception:pass                # this model works only with its own size
        if not s.free:
            s.n=ort.InferenceSession(path,o,providers=['CPUExecutionProvider']);i=s.n.get_inputs()[0]
            s.name=i.name;s.sz=i.shape[2]
            if not isinstance(s.sz,int):raise ValueError('the model must have a fixed input size')
    def grid(s,h,w):
        """Position and step of every cell the model answers for."""
        if (h,w) not in s.grids:
            g=[];st=[]
            for k in(8,16,32):
                yv,xv=np.meshgrid(np.arange(h//k),np.arange(w//k),indexing='ij')
                g.append(np.stack((xv,yv),2).reshape(-1,2));st.append(np.full((h//k*(w//k),1),k))
            s.grids[h,w]=np.concatenate(g),np.concatenate(st)
        return s.grids[h,w]
    def __call__(s,im,conf=.25,square=False):
        h,w=im.shape[:2];r=min(s.sz/h,s.sz/w);H=W=s.sz
        if s.free and not square:H,W=(max(32,-(-int(v*r)//32)*32) for v in(h,w))   # the model works in steps of 32
        q=np.full((H,W,3),114,np.uint8)
        q[:int(h*r),:int(w*r)]=cv2.resize(im,(int(w*r),int(h*r)))
        if s.rgb:q=q[:,:,::-1]
        x=np.ascontiguousarray(q.transpose(2,0,1)[None],np.float32)
        o=s.n.run(None,{s.name:x})[0][0]
        g,st=s.grid(H,W);xy=(o[:,:2]+g)*st;wh=np.exp(np.minimum(o[:,2:4],10))*st
        P=o[:,4:5]*o[:,5:];c=P.argmax(1);p=P.max(1);k=p>conf
        if not k.any():return []
        b=np.concatenate((xy-wh/2,wh),1)[k]/r;c=c[k];p=p[k]
        j=cv2.dnn.NMSBoxesBatched(b.tolist(),p.tolist(),c.tolist(),conf,.45)
        return [(COCO.get(int(c[i]),f'other{c[i]}'),round(float(p[i]),2),[int(v) for v in b[i]]) for i in np.array(j).flatten()]
    def check(s):
        """Checks that the model has YOLOX input and output."""
        i=s.n.get_inputs()[0];n=len(s.grid(s.sz,s.sz)[0])
        if i.type!='tensor(float)' or not s.free and list(i.shape[1:])!=[3,s.sz,s.sz]:raise ValueError(f'input {i.type} {i.shape}: float [1,3,N,N] required')
        o=s.n.run(None,{s.name:np.zeros((1,3,s.sz,s.sz),np.float32)})[0]
        if o.ndim!=3 or o.shape[1]!=n or o.shape[2]<6:raise ValueError(f'output {o.shape}: raw YOLOX output required [1,{n},5+classes]')
