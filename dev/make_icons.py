"""Draws the home-screen icon (light: darker lime ring ~90% full with a navy % on white, Rob 2027-01-01; the ring is 87% of the width, Rob 2026-12-25). Run from the repo root: python3 dev/make_icons.py"""
import math,sys
from PIL import Image, ImageDraw
K=1.36  # size of the whole drawing (1 = the first version, ring 64% of the width); the header logo in page.py matches it
def icon(size, path):
    S=8; W=size*S; im=Image.new("RGB",(W,W),"#ffffff"); d=ImageDraw.Draw(im)
    c=W/2; r=W*0.32*K; w=int(W*0.10*K)
    box=[c-r,c-r,c+r,c+r]
    d.arc(box,0,360,fill="#cbd5e1",width=w)
    a0,a1=-90,-90+324  # 90% of the ring
    d.arc(box,a0,a1,fill="#65a30d",width=w)
    for a in (a0,a1):  # round caps
        x=c+(r-w/2)*math.cos(math.radians(a)); y=c+(r-w/2)*math.sin(math.radians(a))
        d.ellipse([x-w/2,y-w/2,x+w/2,y+w/2],fill="#65a30d")
    # percent sign, drawn as shapes
    s=W*0.16*K; t=W*0.028*K
    d.line([(c+s*0.55,c-s*0.6),(c-s*0.55,c+s*0.6)],fill="#0f1626",width=int(t*1.3))
    for dx,dy in ((-0.42,-0.4),(0.42,0.4)):
        x,y=c+dx*s,c+dy*s; rr=s*0.2
        d.ellipse([x-rr,y-rr,x+rr,y+rr],outline="#0f1626",width=int(t))
    im.resize((size,size),Image.LANCZOS).save(path)
icon(180,"icons/apple-touch-icon.png"); icon(32,"icons/favicon-32.png")
icon(144,"icons/og-icon.png")  # link preview; under 150 px so Messages shows it as a small icon, not a banner
