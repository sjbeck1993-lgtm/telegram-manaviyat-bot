import numpy as np, cv2, subprocess, math, sys
from PIL import Image, ImageDraw, ImageFont
W,H,FPS,DUR=1920,1080,30,24
rng=np.random.default_rng(7)
FD='/usr/share/fonts/truetype/dejavu/'
def fit(lines,fontfile,maxw,cap):
    s=cap
    while s>30:
        f=ImageFont.truetype(fontfile,s)
        if max(f.getlength(l) for l in lines)<=maxw: return f
        s-=2
    return f
def line_layers(lines,font,cy,lh):
    """one RGBA-alpha mask per line (float HxW)"""
    out=[];n=len(lines);y0=cy-(n*lh)/2
    for i,l in enumerate(lines):
        im=Image.new('L',(W,H),0);d=ImageDraw.Draw(im)
        w=font.getlength(l);d.text(((W-w)/2,y0+i*lh),l,font=font,fill=255)
        out.append(np.asarray(im,dtype=np.float32)/255)
    return out
A_lines=["Нуронийлар – ёшлар тарбияси","ва эзгу қадриятларнинг","тарғиботчиси"]
B_lines=["“Ёш авлодимизни баркамол, эл-юрт учун","фидоий инсонлар қилиб тарбиялашда","биз муҳтарам нуронийларимизга таянамиз”"]
FD2='/home/user/telegram-manaviyat-bot/zastavka/'
fa=fit(A_lines,FD2+'cormorant-garamond-700-normal.ttf',1560,170)
fb=fit(B_lines,FD2+'cormorant-garamond-600-italic.ttf',1560,100)
LA=line_layers(A_lines,fa,560,fa.size*1.18)
LB=line_layers(B_lines,fb,560,fb.size*1.38)
# header
hf=ImageFont.truetype(FD2+'cormorant-garamond-700-normal.ttf',46)
hm=Image.new('L',(W,H),0);d=ImageDraw.Draw(hm)
ht="А В Л О Д   У Ч Р А Ш У В И";nf=ImageFont.truetype(FD+"DejaVuSerif-Bold.ttf",40)
w3=nf.getlength("3")+34;w=hf.getlength(ht)+w3
x0=(W-w)/2;d.text((x0,121),"3",font=nf,fill=255);d.text((x0+w3,118),ht,font=hf,fill=255)
d.rectangle([(W-w)/2-250,142,(W-w)/2-40,144],fill=255);d.rectangle([(W+w)/2+40,142,(W+w)/2+250,144],fill=255)
HM=np.asarray(hm,dtype=np.float32)/255
# bottom line
bm=Image.new('L',(W,H),0);d=ImageDraw.Draw(bm);d.rectangle([W/2-220,905,W/2+220,907],fill=255)
BM=np.asarray(bm,dtype=np.float32)/255
glowk=lambda m:cv2.GaussianBlur(m,(0,0),22)
GA=[glowk(m) for m in LA];GB=[glowk(m) for m in LB]
# background pieces
yy=np.linspace(0,1,H,dtype=np.float32)[:,None]
base=np.zeros((H,W,3),np.float32)
top=np.array([8,38,34],np.float32);bot=np.array([3,16,16],np.float32)  # RGB
base[:]=(top*(1-yy)[...,None]+bot*yy[...,None]) if False else (top[None,None]*(1-yy)[:,:,None]+bot[None,None]*yy[:,:,None])
fx=np.linspace(-1,1,W,dtype=np.float32)[None,:];fy=np.linspace(-1,1,H,dtype=np.float32)[:,None]
vig=np.clip(1-0.55*(fx**2*0.7+fy**2*0.9),0.25,1)[...,None]
# fog fields
def field(gw,gh):return rng.random((gh,gw)).astype(np.float32)
fogs=[(field(8,5),field(8,5),0.9),(field(14,8),field(14,8),1.3),(field(24,14),field(24,14),1.9)]
# rays (low res)
rw,rh=480,270
SX,SY=np.meshgrid(np.linspace(0,3.2,480,dtype=np.float32),np.linspace(0,1.8,270,dtype=np.float32))
px=np.linspace(0,W,rw)[None,:];py=np.linspace(0,H,rh)[:,None]
sx,sy=1560,-260
ang=np.arctan2(py-sy,px-sx);dist=np.hypot(px-sx,py-sy)
fall=np.clip(1-dist/1900,0,1)**1.4
# particles
N=170
P=dict(x=rng.random(N)*W,y=rng.random(N)*H,v=rng.uniform(8,38,N),r=rng.uniform(1.2,5,N),
       ph=rng.random(N)*6.28,sp=rng.uniform(.6,2,N),dr=rng.uniform(-14,14,N),big=rng.random(N)<0.18)
gold=np.array([232,195,106],np.float32)
def smooth(t):t=np.clip(t,0,1);return t*t*(3-2*t)
def scene_alpha(t):
    # A 0.4-11.4, B 12.4-23.4 with 1s fades; loop gap at end
    a=smooth((t-0.4)/1)*smooth((11.6-t)/1)
    b=smooth((t-12.4)/1)*smooth((23.6-t)/1)
    return a,b
def render(t):
    img=base.copy()
    # silk
    sw,sh=480,270
    X=SX;Y=SY
    wx=X+0.35*np.sin(Y*2.1+t*0.22)+0.2*np.sin(Y*4.3-t*0.17)
    wy=Y+0.30*np.sin(X*1.7-t*0.19)
    h=(np.sin(wx*3.1+wy*1.3+t*0.35)*1.0+np.sin(wx*5.7-wy*2.2-t*0.28)*0.55+np.sin(wy*4.1+wx*1.1+t*0.21)*0.5+np.sin(wx*1.4+t*0.12)*0.9)
    gy,gx=np.gradient(h)
    nx=-gx*6.5;ny=-gy*6.5;nz=np.ones_like(h);nl=np.sqrt(nx*nx+ny*ny+1)
    L=np.array([-0.55,-0.6,0.58]);L/=np.linalg.norm(L)
    dif=np.clip((nx*L[0]+ny*L[1]+L[2])/nl,0,1)
    hv=np.array([0,0,1.0]);Hh=L+hv;Hh/=np.linalg.norm(Hh)
    spec=np.clip((nx*Hh[0]+ny*Hh[1]+Hh[2])/nl,0,1)**38
    c0=np.array([3,18,19],np.float32);c1=np.array([14,92,76],np.float32);c2=np.array([255,214,120],np.float32)
    silkc=c0+dif[...,None]**1.6*(c1-c0)*2.4+spec[...,None]*c2*0.9
    silkc=cv2.resize(silkc.astype(np.float32),(W,H),interpolation=cv2.INTER_CUBIC)
    img=silkc*0.9+base*0.1
    # rays
    r=np.zeros((rh,rw),np.float32)
    for i,(fq,ph,sp) in enumerate([(9,0,.18),(17,1.7,-.12),(31,3.1,.09),(5,.4,.07)]):
        r+=np.maximum(0,np.sin(ang*fq+ph+t*sp*2))**3*(1.0/(i+1.4))
    r=cv2.resize(r*fall*(0.8+0.2*math.sin(t*.5)),(W,H),interpolation=cv2.INTER_CUBIC)
    r=cv2.GaussianBlur(r,(0,0),10)
    img+=r[...,None]*np.array([170,130,55],np.float32)*0.5
    # particles
    sharp=np.zeros((H//2,W//2,3),np.float32);soft=np.zeros_like(sharp)
    for i in range(N):
        y=(P['y'][i]-P['v'][i]*t)%H;x=(P['x'][i]+P['dr'][i]*math.sin(t*.4+P['ph'][i])*3+P['dr'][i]*t*.5)%W
        tw=0.55+0.45*math.sin(t*P['sp'][i]+P['ph'][i])
        if P['big'][i]:
            cv2.circle(soft,(int(x/2),int(y/2)),int(P['r'][i]*6),tuple(float(c) for c in gold*0.22*tw),-1,cv2.LINE_AA)
        else:
            cv2.circle(sharp,(int(x/2),int(y/2)),max(1,int(P['r'][i]/2)),tuple(float(c) for c in gold*tw),-1,cv2.LINE_AA)
    soft=cv2.GaussianBlur(soft,(0,0),7)
    sharp=cv2.addWeighted(sharp,1,cv2.GaussianBlur(sharp,(0,0),4),1.6,0)
    img+=cv2.resize(soft+sharp,(W,H),interpolation=cv2.INTER_LINEAR)
    img*=vig*(1-0.28*np.exp(-((fx/0.75)**2+((fy-0.1)/0.42)**2))[...,None])
    # text
    a,b=scene_alpha(t)
    def comp(L,G,sc,al,t0,gap,drift):
        nonlocal img
        for i,(m,g) in enumerate(zip(L,G)):
            p=smooth((t-t0-i*gap)/1.1)*al
            if p<=0.001:continue
            dy=int((1-p)*drift)
            mm=np.roll(m,dy,axis=0);gg=np.roll(g,dy,axis=0)
            # shimmer band
            cx=((t*260)%(W+1200))-600
            band=np.exp(-((np.arange(W,dtype=np.float32)-cx-np.arange(H,dtype=np.float32)[:,None]*0.5)/220)**2)
            col=np.array([246,226,163],np.float32)[None,None]*(1)+np.array([60,40,10],np.float32)[None,None]*band[...,None]
            img+=gg[...,None]*gold*0.55*p*(0.8+0.2*math.sin(t*1.3))
            img=img*(1-mm[...,None]*p)+mm[...,None]*p*np.minimum(col,255)
    comp(LA,GA,fa,a,0.4,0.9,40)
    comp(LB,GB,fb,b,12.4,0.9,40)
    # header + divider
    ha=smooth((t-0.2)/1.2)*smooth((23.8-t)/0.8)
    img=img*(1-HM[...,None]*ha)+HM[...,None]*ha*gold
    da=max(a,b)*0.9
    img=img*(1-BM[...,None]*da)+BM[...,None]*da*gold
    # frame
    return np.clip(img,0,255).astype(np.uint8)
def rf(f):return render(f/FPS).tobytes()
if __name__=='__main__':
    if len(sys.argv)>1:
        for tt in sys.argv[1:]:
            cv2.imwrite(f'/tmp/claude-0/s/263837048248/scratchpad/prev_{tt}.png',render(float(tt))[:,:,::-1])
        sys.exit()
    import multiprocessing as mp
    p=subprocess.Popen(['ffmpeg','-y','-loglevel','error','-f','rawvideo','-pix_fmt','rgb24','-s',f'{W}x{H}','-r',str(FPS),'-i','-',
      '-c:v','libx264','-preset','medium','-crf','16','-pix_fmt','yuv420p','-movflags','+faststart','nuroniylar_zastavka.mp4'],stdin=subprocess.PIPE)
    with mp.Pool(4) as pool:
        for f,fr in enumerate(pool.imap(rf,range(FPS*DUR),chunksize=3)):
            p.stdin.write(fr)
            if f%60==0:print(f,flush=True)
    p.stdin.close();p.wait()
