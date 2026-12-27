"""Crea una pagina per disegnare le zone valide.
Uso: crea_zone.py uscita.html telecamera=foto.jpg [altra=foto2.jpg ...]
Il JSON prodotto (senza la parola ZONE) va in zone.json."""
import base64,cv2,re,sys
I={}
for a in sys.argv[2:]:
    c,f=a.split("=",1)
    if not re.fullmatch("[a-z]+",c):sys.exit("nome telecamera: solo lettere minuscole")
    im=cv2.resize(cv2.imread(f),(1280,720))
    I[c]=base64.b64encode(cv2.imencode('.jpg',im,[1,80])[1]).decode()
B=''.join(f'<section data-cam="{c}"><h2>{c.capitalize()}</h2><div class="w"><img alt="Vista {c}" src="data:image/jpeg;base64,{d}"><svg viewBox="0 0 1000 1000" preserveAspectRatio="none"></svg></div><p><button data-a="undo">Annulla punto</button> <button data-a="new">Nuova zona</button> <button data-a="clear">Cancella tutto</button></p></section>' for c,d in I.items())
open(sys.argv[1],'w').write('''<!DOCTYPE html><html lang="it"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Zone valide</title><style>
body{font:16px system-ui;margin:0;padding:16px;background:#161a1d;color:#eee;max-width:1100px;margin:auto}h1{font-size:22px}h2{font-size:18px;margin:24px 0 8px}
.w{position:relative;line-height:0;touch-action:manipulation;cursor:crosshair}img{width:100%}svg{position:absolute;inset:0;width:100%;height:100%}
polygon{fill:#3ddc8455;stroke:#3ddc84;stroke-width:2;vector-effect:non-scaling-stroke}ellipse{fill:#fff}
button{font:inherit;padding:10px 14px;margin:4px 4px 4px 0;border:0;border-radius:6px;background:#3a444b;color:#fff}#copy{background:#1f7a4a}textarea{width:100%;height:90px;box-sizing:border-box;font:13px monospace;background:#0d1012;color:#cfe;border:1px solid #444}</style>
<h1>Disegna dove una persona conta</h1><p>Tocca i bordi della zona di <b>terreno</b> valida (dove poggiano i piedi), un angolo alla volta. Il resto viene ignorato. Se una telecamera non ha zone, vale tutta l'immagine.</p>'''+B+'''<h2>Risultato</h2><p>Copia questo testo e incollalo nella chat.</p><textarea id="out" readonly></textarea><p><button id="copy">Copia</button></p><script>
const Z={};const out=document.getElementById('out');
function draw(){document.querySelectorAll('section').forEach(s=>{const z=Z[s.dataset.cam];s.querySelector('svg').innerHTML=z.map(p=>'<polygon points="'+p.map(q=>q.join(',')).join(' ')+'"/>'+p.map(q=>'<ellipse cx="'+q[0]+'" cy="'+q[1]+'" rx="5" ry="9"/>').join('')).join('')});
const o={};for(const c in Z)o[c]=Z[c].filter(p=>p.length>2);out.value='ZONE '+JSON.stringify(o)}
document.querySelectorAll('section').forEach(s=>{const c=s.dataset.cam;Z[c]=[[]];
s.querySelector('.w').addEventListener('click',e=>{const r=s.querySelector('.w').getBoundingClientRect();const f=v=>Math.max(0,Math.min(1000,Math.round(v*1000)));Z[c][Z[c].length-1].push([f((e.clientX-r.left)/r.width),f((e.clientY-r.top)/r.height)]);draw()});
s.addEventListener('click',e=>{const a=e.target.dataset.a;if(!a)return;const z=Z[c];if(a=='clear')Z[c]=[[]];else if(a=='new'){if(z[z.length-1].length>2)z.push([])}else{if(!z[z.length-1].length&&z.length>1)z.pop();z[z.length-1].pop()}draw()})});
document.getElementById('copy').onclick=async e=>{out.select();try{await navigator.clipboard.writeText(out.value)}catch(x){document.execCommand('copy')}e.target.textContent='Copiato'};draw()</script></html>''')
