import os, csv, io, json, hmac, hashlib, base64, time, urllib.request, urllib.parse, threading
from datetime import datetime, date
from zoneinfo import ZoneInfo
from collections import Counter
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
TZ = ZoneInfo("America/Sao_Paulo")
SHEET_ID = os.environ.get("SHEET_ID","")
GID = os.environ.get("SHEET_GID","")
TAB = os.environ.get("SHEET_TAB","BLOQUEIO ")
PASSWORD = os.environ.get("OPERATOR_PASSWORD","")
GOOGLE_JSON = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON","")
LOCK = threading.Lock()
CACHE = {"at":0, "data":None}

def source_rows():
    if not SHEET_ID or not GID: raise RuntimeError("Fonte não configurada")
    if GOOGLE_JSON:
        from google.oauth2.service_account import Credentials
        from google.auth.transport.requests import AuthorizedSession
        creds = Credentials.from_service_account_info(json.loads(GOOGLE_JSON), scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
        a1 = "'" + TAB.replace("'","''") + "'!A:E"
        url = "https://sheets.googleapis.com/v4/spreadsheets/" + urllib.parse.quote(SHEET_ID,safe="") + "/values/" + urllib.parse.quote(a1,safe="") + "?valueRenderOption=FORMATTED_VALUE"
        r = AuthorizedSession(creds).get(url,timeout=15)
        r.raise_for_status()
        return r.json()["values"]
    url = "https://docs.google.com/spreadsheets/d/" + urllib.parse.quote(SHEET_ID,safe="") + "/export?format=csv&gid=" + urllib.parse.quote(GID,safe="")
    req=urllib.request.Request(url,headers={"User-Agent":"Lagoa-Bloqueios/1.0","Cache-Control":"no-cache"})
    with urllib.request.urlopen(req,timeout=15) as r:
        data=r.read(5_000_001)
    if len(data)>5_000_000: raise ValueError("Fonte excedeu limite")
    return list(csv.reader(io.StringIO(data.decode("utf-8-sig"))))

def parse_date(x):
    for fmt in ("%d/%m/%Y","%Y-%m-%d","%d/%m/%y"):
        try: return datetime.strptime(str(x).strip(),fmt).date()
        except ValueError: pass
    raise ValueError("Data inválida")

def normalize(rows):
    header = next((i for i,r in enumerate(rows[:10]) if len(r)>=5 and str(r[1]).strip().upper()=="CHECK-IN" and str(r[2]).strip().upper()=="CHECK-OUT" and str(r[3]).strip().upper()=="HOTEL" and str(r[4]).strip().upper()=="STATUS"),None)
    if header is None: raise ValueError("Cabeçalho inesperado")
    counts=Counter()
    invalid=0
    for raw in rows[header+1:]:
        a,b,c,d,e=(list(raw)+[""]*5)[:5]
        if not str(a).strip() or str(e).strip(): continue
        try:
            start,end=parse_date(b),parse_date(c)
            hotel=str(d).strip().upper()
            if end<=start or hotel not in ("LAGOA JARDINS","LAGOA ECO TOWERS"): raise ValueError()
            counts[(start.isoformat(),end.isoformat(),hotel,(end-start).days)]+=1
        except ValueError: invalid+=1
    return {"updatedAt":datetime.now(TZ).isoformat(),"invalid":invalid,"rows":[{"checkIn":a,"checkOut":b,"hotel":c,"nights":d,"quantity":q} for (a,b,c,d),q in sorted(counts.items())]}

def load():
    with LOCK:
        now=time.monotonic()
        if CACHE["data"] is not None and now-CACHE["at"]<8: return CACHE["data"]
        result=normalize(source_rows())
        CACHE.update(at=time.monotonic(),data=result)
        return result

class Handler(BaseHTTPRequestHandler):
    def log_message(self,format,*args):
        pass
    def send(self,code,body,ctype="text/plain; charset=utf-8",extra=None):
        if isinstance(body,str): body=body.encode()
        self.send_response(code)
        self.send_header("Content-Type",ctype)
        self.send_header("Content-Length",str(len(body)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("X-Frame-Options","DENY")
        self.send_header("X-Robots-Tag","noindex, nofollow")
        for k,v in (extra or {}).items(): self.send_header(k,v)
        self.end_headers()
        self.wfile.write(body)
    def auth(self):
        if not PASSWORD: return False
        try:
            auth=self.headers.get("Authorization","")
            if not auth.startswith("Basic "): return False
            val=base64.b64decode(auth[6:],validate=True).decode("utf-8")
            return hmac.compare_digest(val.encode(),("operador:"+PASSWORD).encode())
        except Exception: return False
    def do_GET(self):
        path=urllib.parse.urlsplit(self.path).path
        if path=="/health": return self.send(200,"ok")
        if not PASSWORD: return self.send(503,"Acesso ainda não configurado.")
        if not self.auth(): return self.send(401,"Informe o acesso da equipe.",extra={"WWW-Authenticate":'Basic realm="Lagoa Experience", charset="UTF-8"'})
        if path=="/api/disponibilidade":
            try: return self.send(200,json.dumps(load(),ensure_ascii=False),"application/json; charset=utf-8")
            except Exception: return self.send(503,json.dumps({"error":"Não foi possível consultar a planilha. Tente novamente."},ensure_ascii=False),"application/json; charset=utf-8")
        if path=="/logo.webp":
            try: return self.send(200,base64.b64decode((HERE/"logo.b64").read_text()),"image/webp")
            except Exception: return self.send(404,"")
        if path=="/": return self.send(200,(HERE/"index.html").read_bytes(),"text/html; charset=utf-8")
        return self.send(404,"Página não encontrada")

if __name__=="__main__":
    ThreadingHTTPServer(("0.0.0.0",int(os.environ.get("PORT","10000"))),Handler).serve_forever()
