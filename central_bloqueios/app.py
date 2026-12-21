import os, csv, io, json, base64, hmac, hashlib, uuid, re, time, urllib.request, urllib.parse, threading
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
GOOGLE_JSON = os.environ.get("GOOGLE_SERVICE_ACCOUNT_JSON","")
LOCK = threading.Lock()
CACHE = {"at":0, "data":None}

def source_rows():
    if not SHEET_ID or not GID: raise RuntimeError("Fonte não configurada")
    if GOOGLE_JSON:
        from google.oauth2.service_account import Credentials
        from google.auth.transport.requests import AuthorizedSession
        creds = Credentials.from_service_account_info(json.loads(GOOGLE_JSON), scopes=["https://www.googleapis.com/auth/spreadsheets.readonly"])
        a1 = "'" + TAB.replace("'","''") + "'!A:Z"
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


API_URL=os.environ.get("REQUESTS_API_URL","")
API_KEY=os.environ.get("REQUESTS_API_KEY","")
ADMIN_PASSWORD=os.environ.get("ADMIN_PASSWORD","")
ADMIN_USER="gestor"
SOURCE_CACHE={"at":0,"slots":None,"invalid":0}
API_LOCK=threading.RLock()
UUID_RE=re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
class AppError(Exception):
    def __init__(self,status,message): self.status=status; self.message=message

def api(action,**params):
    if not API_URL or not API_KEY: raise AppError(503,"Módulo de solicitações indisponível.")
    req=urllib.request.Request(API_URL,data=json.dumps(dict(action=action,**params)).encode(),headers={"Content-Type":"application/json","x-lagoa-key":API_KEY},method="POST")
    try:
        with urllib.request.urlopen(req,timeout=12) as r: return json.loads(r.read(8_000_000))
    except urllib.error.HTTPError as e:
        if e.code==409: raise AppError(409,"A unidade ou solicitação já foi alterada. Atualize e tente novamente.")
        raise AppError(503,"Não foi possível acessar o banco de solicitações.")
    except Exception: raise AppError(503,"Não foi possível acessar o banco de solicitações.")

def slots(force=False):
    with LOCK:
        now=time.monotonic()
        if not force and SOURCE_CACHE["slots"] is not None and now-SOURCE_CACHE["at"]<8:
            return SOURCE_CACHE["slots"],SOURCE_CACHE["invalid"]
        rows=source_rows()
        required=["Nº RESERVA","CHECK-IN","CHECK-OUT","HOTEL","TIPO UH","STATUS","DATA DE SOLICITAÇÃO","DATA DA VENDA"]
        header=next((i for i,r in enumerate(rows[:10]) if all(k in [str(x).strip().upper() for x in r] for k in required)),None)
        if header is None: raise ValueError("Cabeçalho inesperado")
        columns={str(x).strip().upper():i for i,x in enumerate(rows[header]) if str(x).strip()}
        out={}; invalid=0
        status_col=columns["STATUS"]+1
        col_letter=""
        while status_col:
            status_col,rem=divmod(status_col-1,26)
            col_letter=chr(65+rem)+col_letter
        for row_number,raw in enumerate(rows[header+1:],start=header+2):
            def cell(k):
                i=columns[k]
                return str(raw[i]).strip() if i<len(raw) else ""
            a,b,c,d,uh,e,request_date,sale_date=[cell(k) for k in required]
            uh=" ".join(uh.upper().split())
            if not a: continue
            try:
                start,end=parse_date(b),parse_date(c)
                hotel=str(d).strip().upper()
                if end<=start or hotel not in ("LAGOA JARDINS","LAGOA ECO TOWERS") or not uh or len(uh)>80: raise ValueError()
                key=hmac.new(API_KEY.encode(),json.dumps([a,start.isoformat(),end.isoformat(),hotel],ensure_ascii=False,separators=(",",":")).encode(),hashlib.sha256).hexdigest()
                # Conflicting duplicate source rows are conservatively treated as occupied.
                available=not e and not request_date and not sale_date and (key not in out or (out[key]["available"] and out[key]["uhType"]==uh))
                if key in out and out[key]["uhType"]!=uh: invalid+=1
                source_cells=out.get(key,{}).get("sourceCells",[])+[{"row":row_number,"cell":col_letter+str(row_number),"status":e,"uhType":uh,"requestDate":request_date,"saleDate":sale_date,"statusIndex":columns["STATUS"],"requestIndex":columns["DATA DE SOLICITAÇÃO"],"saleIndex":columns["DATA DA VENDA"]}]
                out[key]={"sourceCells":source_cells,"localizer":a,"checkIn":start.isoformat(),"checkOut":end.isoformat(),"hotel":hotel,"uhType":uh,"nights":(end-start).days,"available":available}
            except ValueError:
                if not e: invalid+=1
        SOURCE_CACHE.update(at=time.monotonic(),slots=out,invalid=invalid)
        return out,invalid

def active_requests(): return api("list",active=True)["rows"]

def availability():
    source,invalid=slots()
    requests=active_requests()
    approved={r["slot_key"] for r in requests if r["status"]=="approved"}
    pending={r["slot_key"] for r in requests if r["status"]=="pending"}
    grouped={}
    for key,s in source.items():
        if not s["available"] or key in approved or s["checkIn"]<datetime.now(TZ).date().isoformat(): continue
        group=(s["checkIn"],s["checkOut"],s["hotel"],s["nights"],s["uhType"])
        if group not in grouped: grouped[group]=[0,0]
        grouped[group][0]+=1
        if key in pending: grouped[group][1]+=1
    return {"updatedAt":datetime.now(TZ).isoformat(),"invalid":invalid,"rows":[{"checkIn":a,"checkOut":b,"hotel":c,"nights":d,"uhType":u,"quantity":v[0],"pending":v[1],"requestable":v[0]-v[1]} for (a,b,c,d,u),v in sorted(grouped.items())]}

def public_receipt(row):
    return {"ticket":row["id"],"status":row["status"],"hotel":row["hotel"],"checkIn":row["check_in"],"checkOut":row["check_out"],"createdAt":row["created_at"],"uhType":row.get("uh_type")}

def submit(b):
    name=" ".join(str(b.get("operator","")).split())
    a,bdate,hotel=b.get("checkIn"),b.get("checkOut"),b.get("hotel")
    uh=b.get("uhType")
    if not isinstance(uh,str) or not 1<=len(uh)<=80: raise AppError(400,"Selecione o tipo de UH.")
    ticket=str(b.get("ticket","")).lower()
    if not 2<=len(name)<=100 or not UUID_RE.fullmatch(ticket): raise AppError(400,"Digite seu nome completo e tente novamente.")
    if hotel not in ("LAGOA JARDINS","LAGOA ECO TOWERS") or not isinstance(a,str) or not isinstance(bdate,str): raise AppError(400,"Selecione um período válido.")
    try:
        if date.fromisoformat(a)<datetime.now(TZ).date() or date.fromisoformat(bdate)<=date.fromisoformat(a): raise ValueError()
    except ValueError: raise AppError(400,"Selecione um período futuro válido.")
    with API_LOCK:
        current=active_requests()
        source,_=slots(force=True)
        def request_uh(r): return r.get("uh_type") or source.get(r["slot_key"],{}).get("uhType")
        existing=next((r for r in current if r["id"]==ticket),None)
        if existing and existing["operator_name"]==name and (existing["check_in"],existing["check_out"],existing["hotel"],request_uh(existing))==(a,bdate,hotel,uh):
            return public_receipt(existing)
        if any(r["status"]=="pending" and r["operator_name"].casefold()==name.casefold() and (r["check_in"],r["check_out"],r["hotel"],request_uh(r))==(a,bdate,hotel,uh) for r in current):
            raise AppError(409,"Já existe uma solicitação pendente para seu nome neste período.")
        used={r["slot_key"] for r in current}
        keys=[k for k,s in source.items() if k not in used and s["available"] and (s["checkIn"],s["checkOut"],s["hotel"],s["uhType"])==(a,bdate,hotel,uh)]
        if not keys: raise AppError(409,"Todas as unidades deste período já estão solicitadas ou indisponíveis.")
        created=api("create",row={"id":ticket,"slot_key":keys[0],"operator_name":name,"hotel":hotel,"check_in":a,"check_out":bdate,"uh_type":uh})["row"]
        return public_receipt(created)

def operator_name(row):
    return " ".join(str(row["operator_name"]).split())

def status_for(row):
    return operator_name(row)+("/Venda Efetuada" if row.get("sale_state")=="sold" else "/Aguardando Venda")

def same_status(a,b):
    return re.sub(r"\s*/\s*","/",str(a).strip()).casefold()==re.sub(r"\s*/\s*","/",str(b).strip()).casefold()

def event_day(value):
    return datetime.fromisoformat(value.replace("Z","+00:00")).astimezone(TZ).date()

def date_matches(value,day):
    if not day: return not value
    try:
        return ("numberValue" in value and value["numberValue"]==(day-date(1899,12,30)).days) or ("stringValue" in value and parse_date(value["stringValue"])==day)
    except (ValueError,TypeError): return False

def commercial_targets(row,sv,gv,hv,release=False,regularize=False,reverse_sale=False):
    # Only the exact operator and known historical formats may be changed.
    # Existing historical dates must match recorded events before being replaced.
    if any("formulaValue" in v for v in (sv,gv,hv)):
        raise ValueError("Há fórmula nos campos. Nenhum valor foi alterado.")
    name=operator_name(row)
    waiting=name+"/Aguardando Venda"
    sold_status=name+"/Venda Efetuada"
    old_sold="UTILIZADO/"+name
    request_day=event_day(row["created_at"])
    approval_day=event_day(row["decided_at"])
    sold=row.get("sale_state")=="sold"
    sale_day=date.fromisoformat(row["sale_date"]) if sold else None
    current=sv.get("stringValue","")
    is_waiting=same_status(current,waiting)
    is_sold=same_status(current,sold_status)
    is_old_name=same_status(current,name)
    is_old_sold=same_status(current,old_sold)
    if sv and (not current or not any((is_waiting,is_sold,is_old_name,is_old_sold))):
        raise ValueError("Status pertence a outra operação. Nenhum valor foi alterado.")
    if not sv and (gv or hv):
        raise ValueError("Data sem status correspondente. Confira a origem.")
    # A sale date in the new H column is never erased by a non-sale operation.
    if hv and (not sold or not date_matches(hv,sale_day)):
        raise ValueError("A coluna H contém uma data de venda divergente. Confira a planilha.")
    if is_sold and not sold:
        raise ValueError("A planilha indica venda efetuada. Confira antes de alterar ou liberar.")
    allowed_g=[request_day]
    if is_old_sold:
        allowed_g.append(approval_day)
        if sold: allowed_g.append(sale_day)
    if gv and not any(date_matches(gv,day) for day in allowed_g):
        raise ValueError("Data da coluna G diverge dos eventos registrados. Confira antes de alterar.")
    if reverse_sale:
        if not sold: raise ValueError("Somente vendas confirmadas podem ser desfeitas.")
        if not (is_sold or is_waiting or is_old_sold or is_old_name or not sv):
            raise ValueError("Status divergente da venda.")
        return waiting,request_day,None
    if release:
        if sold or hv or is_sold: raise ValueError("Venda confirmada. Não é permitido liberar como não vendido.")
        if is_old_sold and row.get("sale_state") is not None:
            raise ValueError("Status antigo de utilização exige conferência manual.")
        return "",None,None
    if regularize:
        if row.get("sale_state") is not None: raise ValueError("Somente registros antigos podem ser regularizados.")
        return waiting,request_day,None
    if sold: return sold_status,request_day,sale_day
    if row.get("sale_state") is None: raise ValueError("Registro antigo: classifique a venda antes de sincronizar.")
    if is_old_sold: raise ValueError("Status antigo de utilização exige conferência manual.")
    return waiting,request_day,None

def sync_sheet(row,release=False,dry_run=False,regularize=False,reverse_sale=False):
    if not GOOGLE_JSON:
        return {"ok":False,"message":"Gravação automática não configurada. A gestão precisa autorizar a conta de serviço do Google."}
    stage="credencial"
    try:
        from google.oauth2.service_account import Credentials
        from google.auth.transport.requests import AuthorizedSession
        creds=Credentials.from_service_account_info(json.loads(GOOGLE_JSON),scopes=["https://www.googleapis.com/auth/spreadsheets"])
        session=AuthorizedSession(creds)
        root="https://sheets.googleapis.com/v4/spreadsheets/"+urllib.parse.quote(SHEET_ID,safe="")
        # Match the immutable request key again against the current sheet before each write.
        stage="localizar"
        source,_=slots(force=True)
        slot=source.get(row["slot_key"])
        if not slot or (row.get("uh_type") and row["uh_type"]!=slot["uhType"]):
            return {"ok":False,"message":"Localizador ou tipo de UH divergente. Confira a planilha."}
        cells=slot.get("sourceCells",[])
        if len(cells)!=1:
            return {"ok":False,"message":"Localizador duplicado ou ausente. Resolva a divergência antes da gravação."}
        cell=cells[0]
        if not release and not regularize and row.get("sale_state") is None:
            return {"ok":False,"message":"Registro anterior à mudança. Classifique a venda antes de sincronizar."}
        if not row.get("decided_at"):
            return {"ok":False,"message":"A data de aprovação não está registrada."}
        request_day=event_day(row["created_at"])
        # Read the exact row using the numeric sheet ID, including formulas; never overwrite formulas.
        n=cell["row"]; end=max(cell["statusIndex"],cell["requestIndex"],cell["saleIndex"])+1
        stage="conferir linha"
        rr=session.post(root+":getByDataFilter",json={"dataFilters":[{"gridRange":{"sheetId":int(GID),"startRowIndex":n-1,"endRowIndex":n,"startColumnIndex":0,"endColumnIndex":max(end,26)}}],"includeGridData":True},params={"fields":"sheets(properties(sheetId,title),data(startRow,startColumn,rowData(values(userEnteredValue,formattedValue))) )".replace(" ","")},timeout=12)
        rr.raise_for_status()
        sheet=rr.json()["sheets"][0]
        if sheet["properties"]["title"]!=TAB: raise ValueError("tab")
        vals=sheet["data"][0]["rowData"][0]["values"]
        def val(i): return vals[i] if i<len(vals) else {}
        # Refresh header positions from source read; verify reservation, date, hotel, UH again using formatted cells.
        fresh=source_rows()
        head=next(r for r in fresh[:10] if all(x in [str(v).strip().upper() for v in r] for x in ["Nº RESERVA","CHECK-IN","CHECK-OUT","HOTEL","TIPO UH","STATUS","DATA DE SOLICITAÇÃO","DATA DA VENDA"]))
        cols={str(v).strip().upper():i for i,v in enumerate(head) if str(v).strip()}
        def display(k): return str(val(cols[k]).get("formattedValue","")).strip()
        if cols["STATUS"]!=cell["statusIndex"] or cols["DATA DE SOLICITAÇÃO"]!=cell["requestIndex"] or cols["DATA DA VENDA"]!=cell["saleIndex"] or display("Nº RESERVA")!=slot["localizer"] or parse_date(display("CHECK-IN")).isoformat()!=slot["checkIn"] or parse_date(display("CHECK-OUT")).isoformat()!=slot["checkOut"] or display("HOTEL").upper()!=slot["hotel"] or " ".join(display("TIPO UH").upper().split())!=slot["uhType"]:
            return {"ok":False,"message":"A linha mudou durante a conferência. Atualize e tente novamente."}
        sv=val(cell["statusIndex"]).get("userEnteredValue") or {}
        gv=val(cell["requestIndex"]).get("userEnteredValue") or {}
        hv=val(cell["saleIndex"]).get("userEnteredValue") or {}
        try:
            target_status,target_request,target_sale=commercial_targets(row,sv,gv,hv,release,regularize,reverse_sale)
        except ValueError as exc:
            return {"ok":False,"message":str(exc)}
        if dry_run:
            return {"ok":True,"message":"Conferência das três colunas sem alteração concluída."}
        updates=[]
        def date_value(day):
            return {"numberValue":(day-date(1899,12,30)).days} if day else {}
        for idx,value,old_value,day in [
            (cell["statusIndex"],{"stringValue":target_status} if target_status else {},sv,None),
            (cell["requestIndex"],date_value(target_request),gv,target_request),
            (cell["saleIndex"],date_value(target_sale),hv,target_sale)]:
            if value==old_value and (not day or str(val(idx).get("formattedValue",""))==day.strftime("%d/%m/%Y")): continue
            data={"userEnteredValue":value} if value else {}
            fields="userEnteredValue"
            if day:
                data["userEnteredFormat"]={"numberFormat":{"type":"DATE","pattern":"dd/mm/yyyy"}}
                fields+=",userEnteredFormat.numberFormat"
            updates.append({"updateCells":{"range":{"sheetId":int(GID),"startRowIndex":n-1,"endRowIndex":n,"startColumnIndex":idx,"endColumnIndex":idx+1},"rows":[{"values":[data]}],"fields":fields}})
        if updates:
            stage="gravar situação comercial"
            response=session.post(root+":batchUpdate",json={"requests":updates},timeout=15)
            response.raise_for_status()
        with LOCK: SOURCE_CACHE.update(at=0,slots=None)
        stage="validar situação comercial"
        checked,_=slots(force=True)
        found=checked.get(row["slot_key"],{})
        v=found.get("sourceCells",[])
        def formatted(day): return day.strftime("%d/%m/%Y") if day else ""
        if len(v)==1 and v[0]["status"]==target_status and v[0]["requestDate"]==formatted(target_request) and v[0]["saleDate"]==formatted(target_sale) and found.get("uhType")==slot["uhType"] and (not release or found.get("available")):
            print("Google Sheets situação comercial confirmada",flush=True)
            return {"ok":True,"message":"Situação comercial registrada e conferida na planilha."}
        return {"ok":False,"message":"Não foi possível confirmar a atualização. Confira a origem e tente novamente."}
    except Exception as exc:
        with LOCK: SOURCE_CACHE.update(at=0,slots=None)
        response=getattr(exc,"response",None)
        code=getattr(response,"status_code",None)
        print("Google Sheets sync falhou; etapa="+stage+"; tipo="+type(exc).__name__+"; HTTP="+str(code),flush=True)
        reason={400:"Solicitação inválida para o Google",401:"Credencial não autorizada",403:"Permissão de escrita ou API não habilitada",404:"Planilha ou rota não encontrada",429:"Limite de requisições do Google"}.get(code,"Erro de integração")
        return {"ok":False,"message":reason+" na etapa "+stage+". Confira a origem e tente sincronizar novamente."}

def retry_sheet(b):
    ticket=str(b.get("ticket","")).lower()
    if not UUID_RE.fullmatch(ticket): raise AppError(400,"Protocolo inválido.")
    with API_LOCK:
        row=next((r for r in active_requests() if r["id"]==ticket and r["status"]=="approved"),None)
        if not row: raise AppError(409,"Somente aprovações ativas podem ser sincronizadas.")
        return sync_sheet(row)

def audit_request(row,slot,source_ok):
    if row["status"]!="approved": return {"state":"not_applicable","cells":[]}
    if not source_ok: return {"state":"unverified","cells":[]}
    if not slot: return {"state":"missing","cells":[]}
    cells=slot.get("sourceCells",[])
    types={x["uhType"] for x in cells}
    blank=[x for x in cells if not x["status"]]
    if not cells or len(types)!=1 or (row.get("uh_type") and row["uh_type"] not in types):
        return {"state":"divergent","cells":cells}
    if row.get("sale_state") is None: return {"state":"legacy","cells":cells}
    if len(cells)!=1: return {"state":"divergent","cells":cells}
    v=cells[0]
    try:
        request_ok=parse_date(v["requestDate"])==event_day(row["created_at"])
        sale_ok=(parse_date(v["saleDate"])==date.fromisoformat(row["sale_date"])) if row.get("sale_state")=="sold" else not v["saleDate"]
    except (ValueError,TypeError): request_ok=False; sale_ok=False
    return {"state":"filled" if v["status"]==status_for(row) and request_ok and sale_ok else "pending","cells":cells}


def admin_list():
    requests=api("list",active=False)["rows"]
    source_ok=True
    try: source,_=slots(force=True)
    except Exception: source={};source_ok=False
    rows=[]
    for r in requests:
        s=source.get(r["slot_key"],{})
        rows.append({k:v for k,v in r.items() if k!="slot_key"}|{
            "localizer":s.get("localizer"),"sourceAvailable":s.get("available"),
            "sourceFound":bool(s),"uhType":r.get("uh_type") or s.get("uhType") or "Não identificado",
            "sourceUhType":s.get("uhType"),
            "uhChanged":bool(r.get("uh_type") and s.get("uhType") and r["uh_type"]!=s["uhType"]),
            "audit":audit_request(r,s,source_ok)
        })
    return {"sourceOk":source_ok,"checkedAt":datetime.now(TZ).isoformat() if source_ok else None,"writeConfigured":bool(GOOGLE_JSON),"rows":rows}

def sale_report(b):
    ticket=str(b.get("ticket","")).strip().lower()
    name=" ".join(str(b.get("operator","")).split()).casefold()
    if not UUID_RE.fullmatch(ticket) or not name: raise AppError(400,"Informe o protocolo e seu nome.")
    with API_LOCK:
        row=next((r for r in active_requests() if r["id"]==ticket and r["status"]=="approved" and " ".join(r["operator_name"].split()).casefold()==name),None)
        if not row or row.get("sale_state") not in ("awaiting","reported","sold"):
            raise AppError(409,"Solicitação não encontrada ou ainda não habilitada para informar venda.")
        if row.get("sale_state")=="awaiting":
            row=api("sale",id=ticket,state="reported",expected="awaiting",note="")["row"]
        return {"message":"Venda já confirmada pela gestão." if row.get("sale_state")=="sold" else "Venda informada. Aguarde a confirmação da gestão."}

def reverse_confirmed_sale(ticket,note):
    if not note or len(note)>500: raise AppError(400,"Informe o motivo do estorno.")
    with API_LOCK:
        row=next((r for r in active_requests() if r["id"]==ticket and r["status"]=="approved"),None)
        if not row or row.get("sale_state")!="sold": raise AppError(409,"A venda não está confirmada.")
        result=sync_sheet(row,reverse_sale=True)
        if not result["ok"]: raise AppError(409,result["message"]+" Venda mantida no sistema.")
        try:
            api("reverse_sale",id=ticket,note=note)
        except AppError:
            raise AppError(503,"Planilha atualizada, mas o banco não confirmou o estorno. Atualize e, se ainda vendido, repita o estorno.")
        return {"message":"Venda desfeita. A unidade continua reservada para o consultor, aguardando nova venda.","sheetSync":result}

def admin_sale(b):
    ticket=str(b.get("ticket","")).lower()
    state=b.get("state"); note=str(b.get("note","")).strip()
    if not UUID_RE.fullmatch(ticket) or state not in ("awaiting","sold","reverse") or len(note)>500:
        raise AppError(400,"Informe uma decisão válida.")
    if state=="reverse": return reverse_confirmed_sale(ticket,note)
    with API_LOCK:
        row=next((r for r in active_requests() if r["id"]==ticket and r["status"]=="approved"),None)
        if not row or row.get("sale_state")=="sold": raise AppError(409,"Solicitação não disponível para esta decisão.")
        old=row.get("sale_state")
        if state=="awaiting":
            if old is None:
                if not note: raise AppError(400,"Justifique a regularização do registro antigo.")
                result=sync_sheet(row,regularize=True)
                if not result["ok"]: raise AppError(409,result["message"])
            elif old!="reported": raise AppError(409,"Já está aguardando venda.")
            updated=api("sale",id=ticket,state=state,expected=old,note=note)["row"]
            return {"message":"Registro classificado como aguardando venda.","sheetSync":sync_sheet(updated)}
        try:
            sale_day=date.fromisoformat(str(b.get("saleDate","")))
            if sale_day>datetime.now(TZ).date(): raise ValueError()
            if old is not None and sale_day<datetime.fromisoformat(row["decided_at"].replace("Z","+00:00")).astimezone(TZ).date(): raise ValueError()
        except ValueError: raise AppError(400,"Informe uma data de venda válida (não futura e, para novas reservas, não anterior à aprovação).")
        updated=api("sale",id=ticket,state="sold",expected=old,note=note,saleDate=sale_day.isoformat())["row"]
        return {"message":"Venda confirmada pela gestão.","sheetSync":sync_sheet(updated)}

def admin_decide(b):
    ticket=str(b.get("ticket","")).lower(); status=b.get("status"); reason=str(b.get("reason","")).strip()
    if not UUID_RE.fullmatch(ticket) or status not in ("approved","rejected","released") or len(reason)>500 or (status in ("rejected","released") and not reason):
        raise AppError(400,"Informe uma decisão válida e a justificativa quando obrigatória.")
    with API_LOCK:
        current=active_requests()
        row=next((r for r in current if r["id"]==ticket),None)
        if not row or row["status"]!=("approved" if status=="released" else "pending"): raise AppError(409,"Solicitação já analisada. Atualize.")
        if status=="approved":
            source,_=slots(force=True)
            slot=source.get(row["slot_key"])
            if not slot: raise AppError(409,"O localizador não foi encontrado na planilha. Confira a origem antes de decidir.")
            if row.get("uh_type") and row["uh_type"]!=slot["uhType"]: raise AppError(409,"O tipo de UH mudou na planilha. Recuse o pedido e solicite novamente na categoria correta.")
            if date.fromisoformat(row["check_in"])<datetime.now(TZ).date(): raise AppError(409,"A data de entrada já passou.")
            if not slot["available"] and b.get("confirmSource") is not True: raise AppError(409,"O localizador já está preenchido na origem. Confirme na gestão se pertence a esta solicitação.")
        if status=="released":
            if row.get("sale_state")=="sold": raise AppError(409,"Venda confirmada. Não é permitido liberar como não vendido.")
            # Keep the original approval active until the source sheet has been cleared and verified.
            result=sync_sheet(row,release=True)
            if not result["ok"]:
                raise AppError(409,result["message"]+" A unidade continua indisponível.")
            try:
                updated=api("decide",id=ticket,status=status,reason=reason)["row"]
            except AppError:
                raise AppError(503,"Campos limpos na planilha, mas não foi possível confirmar a liberação no banco. Atualize o painel e, se ainda aprovada, tente liberar novamente.")
            if date.fromisoformat(row["check_in"])<datetime.now(TZ).date():
                result["message"]+=" O período já passou e não aparece na disponibilidade futura."
            else:
                result["message"]+=" Unidade devolvida à disponibilidade dos operadores."
            print("Liberação e estorno registrados",flush=True)
            return {"ticket":updated["id"],"status":updated["status"],"sheetSync":result}
        updated=api("decide",id=ticket,status=status,reason=reason,reserveOnly=True)["row"]
        return {"ticket":updated["id"],"status":updated["status"],"sheetSync":sync_sheet(updated) if status=="approved" else None}

def operator_page():
    html=(HERE/"index.html").read_text()
    html=html.replace("</style>",OP_CSS+"</style>")
    html=html.replace("Operação comercial · Consulta","Operação comercial · Disponibilidade")
    html=html.replace("Consulta somente leitura","Solicitações à supervisão")
    html=html.replace("Períodos idênticos agrupados; cada unidade representa um bloqueio.","Clique em uma data ou em Solicitar. Pedidos pendentes aguardam a gestão.")
    html=html.replace("<th>Disponíveis</th>","<th>Disponíveis</th><th>Em análise</th><th>Solicitação</th>")
    html=html.replace("filtered.map(r=>'<tr>","filtered.map((r,i)=>'<tr>")
    html=html.replace("<td><strong>'+fmt(r.checkIn)+'</strong></td>","<td><button class=\"date-link\" data-request=\"'+i+'\" '+(r.requestable<1?'disabled':'')+'>'+fmt(r.checkIn)+'</button></td>")
    html=html.replace("<td><span class=\"qty\">'+r.quantity+'</span></td></tr>","<td><span class=\"qty\">'+r.quantity+'</span></td><td>'+r.pending+'</td><td>'+requestButton(r,i)+'</td></tr>")
    html=html.replace("filtered.map(r=>'<article","filtered.map((r,i)=>'<article")
    html=html.replace("<small>'+r.nights+' diária(s)</small></article>","<small>'+r.nights+' diária(s) · '+r.pending+' em análise</small>'+requestButton(r,i)+'</article>")
    html=html.replace("</main>\n<script>",OP_MODAL+"</main>\n<script>")
    html=html.replace("refresh();setInterval(refresh,20000);",OP_JS+"\nrefresh();setInterval(refresh,20000);")
    html=html.replace("</style>",SMART_CSS+"</style>")
    html=html.replace("view='table',filtered=[]","view='smart',filtered=[]")
    html=html.replace('<button class="active" id="tableBtn">Tabela</button>','<button class="active" id="smartBtn">Visão inteligente</button><button id="tableBtn">Tabela</button>')
    html=html.replace('<div class="topline"><div class="actions"><button class="secondary" id="clear">',SMART_FILTERS+'<div class="topline"><div class="actions"><button class="secondary" id="clear">')
    html=html.replace('<div id="notice" class="notice" hidden></div>','<div id="uhSummary" class="uh-summary"></div><div id="notice" class="notice" hidden></div>')
    html=html.replace("Bloqueios disponíveis</small>","Livres para solicitar</small>").replace("Unidades no filtro","Unidades livres no filtro").replace("Períodos distintos","Combinações distintas").replace("Combinações de datas e hotel","Datas, hotel e tipo de UH")
    html=re.sub(r"function render\(\)\{[\s\S]*?(?=async function refresh\(\))",lambda _:SMART_RENDER+"\n",html,count=1)
    html=html.replace("fmt(r.checkOut)+' | '+hotelLabel(r)+' | '+r.quantity+' disponível(is)'","fmt(r.checkOut)+' | '+hotelLabel(r)+' | UH '+r.uhType+' | '+r.requestable+' livre(s)'")
    html=html.replace("chosen={hotel:r.hotel,checkIn:r.checkIn,checkOut:r.checkOut}","chosen={hotel:r.hotel,checkIn:r.checkIn,checkOut:r.checkOut,uhType:r.uhType}")
    html=html.replace("hotelLabel(r)+' · '+fmt(r.checkIn)","hotelLabel(r)+' · UH '+r.uhType+' · '+fmt(r.checkIn)")
    html=html.replace("refresh();setInterval(refresh,20000);",SMART_JS+"\nrefresh();setInterval(refresh,20000);")
    return html

SMART_CSS=".uh-tag{background:#f0edf9;color:#55418b;font-weight:800;padding:6px 10px;border-radius:7px;font-size:12px;white-space:nowrap}.advanced{display:grid;grid-template-columns:1fr 1fr 1fr 1fr;gap:12px;margin:12px 0 16px}.check-wrap{display:flex;gap:8px;align-items:center;min-height:42px}.check-wrap input{width:auto;min-height:0}.check-wrap label{margin:0}.uh-summary{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:10px;margin:0 0 18px}.summary-item{background:white;border:1px solid var(--line);border-left:4px solid var(--blue);border-radius:10px;padding:12px;display:flex;flex-direction:column;gap:3px}.summary-item strong{font-size:25px;color:var(--navy)}.summary-item span,.summary-item small{color:var(--muted);font-size:12px}.day-group{margin-top:20px;border-top:1px solid var(--line);padding-top:16px}.day-heading{display:flex;justify-content:space-between;align-items:center;gap:10px}.day-heading h3{margin:4px 0;color:var(--navy);font-size:17px;text-transform:capitalize}.day-kicker{font-size:10px;font-weight:800;letter-spacing:.12em;color:var(--muted)}.day-count{font-size:12px;color:var(--navy);font-weight:700;background:#edf3fa;border-radius:8px;padding:8px 10px}.pending-note{display:block;font-size:11px;color:#88571c;margin-top:4px}.stay .date-link{font-size:16px;text-align:left;display:block}.stay .request-btn{width:100%}.stay .stay-head{flex-wrap:wrap}@media(max-width:800px){.advanced{grid-template-columns:1fr 1fr}.day-heading{align-items:flex-start}.day-count{max-width:130px;text-align:center}.views{flex-wrap:wrap}}"
SMART_FILTERS="<div class=\"advanced\"><div><label for=\"uh\">Tipo de UH</label><select id=\"uh\"><option value=\"\">Todos os tipos</option></select></div><div><label for=\"month\">Mês de chegada</label><select id=\"month\"><option value=\"\">Todos os meses</option></select></div><div><label for=\"checkout\">Check-out exato</label><input id=\"checkout\" type=\"date\"></div><div><label>Disponibilidade</label><div class=\"check-wrap\"><input id=\"onlyFree\" type=\"checkbox\"><label for=\"onlyFree\">Somente livres para solicitar</label></div></div></div>"
SMART_RENDER="function esc(s){return String(s??'').replace(/[&<>\"']/g,x=>({'&':'&amp;','<':'&lt;','>':'&gt;','\"':'&quot;',\"'\":'&#39;'}[x]))}\nfunction room(r){return '<span class=\"uh-tag\">'+esc(r.uhType)+'</span>'}\nfunction amount(r){return '<span class=\"qty\">'+r.requestable+'</span>'+ (r.pending?'<small class=\"pending-note\">'+r.pending+' em análise</small>':'')}\nfunction stay(r,i){return '<article class=\"stay\"><div class=\"stay-head\"><span class=\"'+classHotel(r)+'\">'+hotelLabel(r)+'</span>'+room(r)+'</div><div class=\"stay-dates\"><div><small>Check-in</small><button class=\"date-link\" data-request=\"'+i+'\" '+(r.requestable<1?'disabled':'')+'>'+fmt(r.checkIn)+'</button></div><div><small>Check-out</small><strong>'+fmt(r.checkOut)+'</strong></div></div><div class=\"stay-head\"><small>'+r.nights+' diária(s)</small><div>'+amount(r)+'</div></div>'+requestButton(r,i)+'</article>'}\nfunction syncSelect(id,items,placeholder){const sel=$(id),old=sel.value;sel.replaceChildren(new Option(placeholder,''),...items.map(x=>new Option(x.label,x.value)));if(items.some(x=>x.value===old))sel.value=old}\nfunction render(){\n if(!data){filtered=[];for(const x of ['total','jardins','eco','periods'])$(x).textContent='—';$('count').textContent='Disponibilidade não confirmada';$('results').innerHTML='<div class=\"empty\">Aguardando conexão com a planilha original.</div>';$('copy').disabled=true;$('uhSummary').replaceChildren();return;}\n const availableTypes=[...new Set(data.rows.map(r=>r.uhType))].sort((a,b)=>a.localeCompare(b,'pt-BR',{numeric:true}));syncSelect('uh',availableTypes.map(x=>({label:x,value:x})),'Todos os tipos');\n const ms=[...new Set(data.rows.map(r=>r.checkIn.slice(0,7)))].sort();syncSelect('month',ms.map(x=>({value:x,label:new Date(x+'-15T12:00:00').toLocaleDateString('pt-BR',{month:'long',year:'numeric'})})),'Todos os meses');\n const f=$('from').value,t=$('to').value,h=$('hotel').value,n=$('nights').value,u=$('uh').value,m=$('month').value,end=$('checkout').value,only=$('onlyFree').checked;\n filtered=data.rows.filter(r=>(!h||h===r.hotel)&&(!f||r.checkIn>=f)&&(!t||r.checkIn<=t)&&(!n||Number(n)===r.nights)&&(!u||u===r.uhType)&&(!m||r.checkIn.startsWith(m))&&(!end||r.checkOut===end)&&(!only||r.requestable>0));\n const sort=$('sort').value;filtered.sort((a,b)=>(sort==='qty'?b.requestable-a.requestable:sort==='nights'?b.nights-a.nights:0)||a.checkIn.localeCompare(b.checkIn)||a.checkOut.localeCompare(b.checkOut)||a.hotel.localeCompare(b.hotel)||a.uhType.localeCompare(b.uhType));\n const total=filtered.reduce((s,r)=>s+r.requestable,0),pending=filtered.reduce((s,r)=>s+r.pending,0);$('total').textContent=total;$('jardins').textContent=filtered.filter(r=>r.hotel==='LAGOA JARDINS').reduce((s,r)=>s+r.requestable,0);$('eco').textContent=filtered.filter(r=>r.hotel==='LAGOA ECO TOWERS').reduce((s,r)=>s+r.requestable,0);$('periods').textContent=filtered.length;$('count').textContent=total+' livre(s) para solicitar · '+pending+' em análise · '+filtered.length+' combinações de período e UH';$('copy').disabled=!filtered.length;\n const summary=new Map();for(const r of filtered){const k=hotelLabel(r)+' · '+r.uhType;summary.set(k,(summary.get(k)||0)+r.requestable)}\n $('uhSummary').innerHTML=[...summary].map(([k,v])=>'<div class=\"summary-item\"><small>'+esc(k)+'</small><strong>'+v+'</strong><span>livres</span></div>').join('');\n if(!filtered.length){$('results').innerHTML='<div class=\"empty\">Nenhum bloqueio encontrado para os filtros selecionados.</div>';return;}\n if(view==='table'){$('results').innerHTML='<div class=\"tablewrap\"><table><thead><tr><th>Hotel</th><th>Tipo UH</th><th>Check-in</th><th>Check-out</th><th>Diárias</th><th>Livres</th><th>Solicitação</th></tr></thead><tbody>'+filtered.map((r,i)=>'<tr><td><span class=\"'+classHotel(r)+'\">'+hotelLabel(r)+'</span></td><td>'+room(r)+'</td><td><button class=\"date-link\" data-request=\"'+i+'\" '+(r.requestable<1?'disabled':'')+'>'+fmt(r.checkIn)+'</button></td><td>'+fmt(r.checkOut)+'</td><td>'+r.nights+'</td><td>'+amount(r)+'</td><td>'+requestButton(r,i)+'</td></tr>').join('')+'</tbody></table></div>';return}\n if(view==='cards'){$('results').innerHTML='<div class=\"cards\">'+filtered.map(stay).join('')+'</div>';return}\n const dates=new Map();filtered.forEach((r,i)=>{if(!dates.has(r.checkIn))dates.set(r.checkIn,[]);dates.get(r.checkIn).push([r,i])});\n $('results').innerHTML=[...dates].sort(([a],[b])=>a.localeCompare(b)).map(([day,items])=>{const sum=items.reduce((s,[r])=>s+r.requestable,0),label=new Date(day+'T12:00:00').toLocaleDateString('pt-BR',{weekday:'long',day:'2-digit',month:'long',year:'numeric'});return '<section class=\"day-group\"><div class=\"day-heading\"><div><span class=\"day-kicker\">CHECK-IN</span><h3>'+esc(label)+'</h3></div><span class=\"day-count\">'+sum+' livre(s) · '+items.length+' opção(ões)</span></div><div class=\"cards\">'+items.map(([r,i])=>stay(r,i)).join('')+'</div></section>'}).join('');\n}"
SMART_JS="for(const id of ['uh','month','checkout','onlyFree'])$(id).addEventListener('change',render);\n$('smartBtn').onclick=()=>{view='smart';$('smartBtn').classList.add('active');$('tableBtn').classList.remove('active');$('cardsBtn').classList.remove('active');render()};\n$('tableBtn').addEventListener('click',()=>$('smartBtn').classList.remove('active'));$('cardsBtn').addEventListener('click',()=>$('smartBtn').classList.remove('active'));\n$('clear').onclick=()=>{for(const x of ['hotel','from','to','nights','uh','month','checkout'])$(x).value='';$('onlyFree').checked=false;$('sort').value='date';render()};"

OP_CSS=".date-link{background:transparent;color:#324977;padding:3px 0;text-decoration:underline;font-weight:800}.request-btn{background:#324977;color:white}.request-btn:disabled{background:#e6ebf1;color:#62748a;opacity:1}dialog{width:min(460px,calc(100% - 30px));border:0;border-radius:18px;padding:24px;color:var(--ink);box-shadow:0 20px 70px #19304b55}dialog::backdrop{background:#172b4d88}dialog h2{margin:0 0 10px}dialog label{margin-top:16px}.modal-actions{display:flex;gap:8px;justify-content:flex-end;margin-top:18px}.receipt{margin:0 0 16px;padding:15px;border:1px solid #c9d9a4;border-radius:12px;background:#f1f8e9;color:#406022;overflow-wrap:anywhere}.request-info{background:#eff5fa;border-radius:10px;padding:13px;margin:12px 0;font-weight:650}"
OP_MODAL="<section class=\"receipt\" style=\"margin:16px 0\"><h3>Já vendeu um bloqueio aprovado?</h3><p>Informe o protocolo da solicitação e seu nome. A gestão confirmará a venda.</p><form id=\"saleReport\"><label for=\"saleTicket\">Protocolo</label><input id=\"saleTicket\" required placeholder=\"Protocolo da solicitação\"><label for=\"saleOperator\">Seu nome completo</label><input id=\"saleOperator\" required maxlength=\"100\"><button class=\"primary\" type=\"submit\">Informar venda</button><p id=\"saleFeedback\" role=\"status\"></p></form></section><div id=\"receipt\" class=\"receipt\" hidden role=\"status\"></div><dialog id=\"requestDialog\"><form id=\"requestForm\"><h2>Solicitar bloqueio</h2><p class=\"hint\">Envie o pedido à gestão. A disponibilidade será confirmada após análise.</p><div id=\"requestInfo\" class=\"request-info\"></div><label for=\"operatorName\">Seu nome completo *</label><input id=\"operatorName\" required minlength=\"2\" maxlength=\"100\" autocomplete=\"name\" placeholder=\"Digite seu nome\"><div id=\"requestError\" class=\"notice error\" hidden role=\"alert\"></div><div class=\"modal-actions\"><button type=\"button\" class=\"secondary\" id=\"requestCancel\">Cancelar</button><button type=\"submit\" class=\"primary\" id=\"requestSubmit\">Enviar solicitação</button></div></form></dialog>"
OP_JS="\nlet chosen=null, ticket=null;\nfunction requestButton(r,i){return '<button class=\"request-btn\" data-request=\"'+i+'\" '+(r.requestable<1?'disabled':'')+'>'+(r.requestable<1?'Em análise':'Solicitar bloqueio')+'</button>';}\n$('results').addEventListener('click',e=>{const btn=e.target.closest('[data-request]');if(!btn||btn.disabled)return;const r=filtered[Number(btn.dataset.request)];if(!r||r.requestable<1)return;chosen={hotel:r.hotel,checkIn:r.checkIn,checkOut:r.checkOut};ticket=crypto.randomUUID();$('requestInfo').textContent=hotelLabel(r)+' · '+fmt(r.checkIn)+' a '+fmt(r.checkOut)+' · '+r.nights+' diária(s)';$('requestError').hidden=true;$('requestDialog').showModal();$('operatorName').focus();});\n$('requestCancel').onclick=()=>$('requestDialog').close();\n$('requestForm').addEventListener('submit',async e=>{e.preventDefault();if(!chosen)return;const operator=$('operatorName').value.trim();$('requestSubmit').disabled=true;$('requestCancel').disabled=true;$('requestError').hidden=true;try{const r=await fetch('/api/solicitar',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({...chosen,operator,ticket}),signal:AbortSignal.timeout(40000)});const v=await r.json();if(!r.ok)throw Error(v.error||'Não foi possível enviar.');$('requestDialog').close();$('receipt').hidden=false;$('receipt').textContent='Solicitação registrada! Protocolo: '+v.ticket.toUpperCase()+' · Aguardando aprovação da gestão.';$('saleTicket').value=v.ticket;$('saleOperator').value=operator;$('receipt').scrollIntoView({behavior:'smooth',block:'nearest'});await refresh();}catch(err){$('requestError').textContent=err.message||'Não foi possível enviar. Tente novamente.';$('requestError').hidden=false;}finally{$('requestSubmit').disabled=false;$('requestCancel').disabled=false;}});\n\n$('saleReport').onsubmit=async e=>{e.preventDefault();const btn=e.currentTarget.querySelector('button');btn.disabled=true;try{const r=await fetch('/api/informar-venda',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ticket:$('saleTicket').value,operator:$('saleOperator').value}),signal:AbortSignal.timeout(40000)});const v=await r.json();$('saleFeedback').textContent=v.message||v.error||'Não foi possível informar.'}catch(e){$('saleFeedback').textContent='Não foi possível concluir. Tente novamente.'}finally{btn.disabled=false}};"
ADMIN_HTML="<!doctype html><html lang=\"pt-BR\"><head><meta charset=\"utf-8\"><meta name=\"viewport\" content=\"width=device-width,initial-scale=1\"><title>Gestão de Bloqueios | Lagoa Experience</title><style>\n:root{--navy:#324977;--blue:#0794c4;--green:#9db84e;--line:#dce5ee;--muted:#697a91}*{box-sizing:border-box}body{margin:0;background:#f4f7fb;font:15px system-ui;color:#253650}header{background:white;border-bottom:1px solid var(--line)}.bar,main{max-width:1280px;margin:auto;padding:18px 24px}.bar{display:flex;align-items:center;justify-content:space-between;gap:10px}.brand{display:flex;align-items:center;gap:15px;font-weight:750;color:var(--navy)}img{width:136px;max-height:60px;object-fit:contain}a{color:var(--navy)}.hero{padding:26px;border-radius:16px;background:linear-gradient(110deg,#324977,#086c9d);color:white}.hero h1{margin:0 0 8px;font-size:32px}.hero p{margin:0;color:#e6f3ff}.metrics{display:grid;grid-template-columns:repeat(4,1fr);gap:12px;margin:18px 0}.metric,.panel{background:white;border:1px solid var(--line);border-radius:14px;padding:18px}.metric{border-top:4px solid #0794c4}.metric:first-child{border-top-color:#ef8736}.metric:nth-child(2){border-top-color:#9db84e}.metric b{display:block;font-size:30px;color:var(--navy)}small,.hint{color:var(--muted);font-size:13px}.top{display:flex;align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap}.top h2{margin:0}.filters{display:flex;gap:10px;margin:16px 0;flex-wrap:wrap}input,select,textarea,button{font:inherit}input,select,textarea{border:1px solid #c9d7e5;border-radius:8px;padding:10px;background:white;min-width:0}button{border:0;border-radius:8px;padding:10px 13px;cursor:pointer;font-weight:700;background:#eef3fa;color:var(--navy)}button:disabled{opacity:.5;cursor:default}.approve{background:#476c25;color:white}.reject{background:#fceae7;color:#a63b32}.primary{background:var(--navy);color:white}.list{display:grid;gap:12px}.item{border:1px solid var(--line);border-radius:12px;padding:15px;display:grid;grid-template-columns:minmax(210px,1.1fr) minmax(200px,1fr) minmax(170px,.8fr);align-items:start;gap:14px}.item h3{margin:0 0 5px;font-size:17px;overflow-wrap:anywhere}.item p{margin:4px 0;overflow-wrap:anywhere}.chip{display:inline-block;font-size:12px;font-weight:750;border-radius:6px;padding:5px 8px;background:#e8eef7;color:var(--navy)}.pending{background:#fff0d7;color:#88571c}.approved{background:#e9f3db;color:#487021}.rejected{background:#fdeae6;color:#a33d30}.released{background:#e5f1fa;color:#146492}.actions{display:flex;gap:7px;flex-wrap:wrap;margin-top:10px}.notice{padding:12px 16px;background:#fff0d9;color:#89511e;border-radius:10px;margin:12px 0}.empty{padding:35px;text-align:center;color:var(--muted)}dialog{width:min(500px,calc(100% - 28px));border:0;border-radius:16px;padding:23px;color:#253650}dialog::backdrop{background:#192d4f99}dialog textarea{width:100%;min-height:100px}dialog label{display:block;margin:12px 0 7px}dialog .actions{justify-content:flex-end}footer{margin:16px 0;color:var(--muted);font-size:12px}@media(max-width:750px){main,.bar{padding:12px}.metrics{grid-template-columns:repeat(2,1fr)}.item{grid-template-columns:1fr}.hero h1{font-size:25px}.brand img{width:105px}.filters>*{flex:1}.hero{padding:20px}}\n\n.audit-panel{margin:0 0 18px;border-left:5px solid #0794c4}.audit-panel.has-issues{border-left-color:#ef8736}.audit-head{display:flex;align-items:center;gap:12px;flex-wrap:wrap;justify-content:space-between}.audit-head h2{margin:0;font-size:20px;color:var(--navy)}.audit-head p{margin:6px 0 0}.audit-button{background:#324977;color:white;display:inline-flex;align-items:center;gap:8px}.audit-count{padding:3px 8px;border-radius:20px;background:#ffffff26;font-size:12px}.audit-stats{display:grid;grid-template-columns:repeat(4,1fr);gap:10px;margin:16px 0}.audit-stat{padding:12px;background:#f4f7fb;border-radius:10px;border:1px solid var(--line)}.audit-stat b{display:block;color:var(--navy);font-size:24px}.audit-stat.alert b{color:#9a541b}.audit-banner{padding:12px 14px;border-radius:9px;background:#edf5df;color:#476b24;margin:12px 0;line-height:1.5}.audit-banner.alert{background:#fff0d9;color:#89511e}.audit-banner.unknown{background:#edf3fa;color:#52657f}.audit-entries{display:grid;gap:10px}.audit-entry{display:grid;grid-template-columns:minmax(190px,1fr) minmax(170px,1fr) minmax(150px,.8fr);gap:10px;border:1px solid var(--line);border-radius:11px;padding:14px}.audit-entry p{margin:5px 0;overflow-wrap:anywhere}.audit-entry strong{color:var(--navy)}.audit-entry .warn{color:#89511e;font-weight:700}.audit-entry .cell-link{display:inline-block;background:#edf3fa;border-radius:7px;padding:7px 10px;text-decoration:none;margin:5px 6px 0 0;font-weight:700}.audit-entry .cell-status{font-size:12px;color:var(--muted)}.audit-entry .actions{margin-top:6px}.audit-entry .actions button{font-size:13px}.audit-hidden[hidden]{display:none!important}@media(max-width:750px){.audit-stats{grid-template-columns:repeat(2,1fr)}.audit-entry{grid-template-columns:1fr}.audit-button{width:100%;justify-content:center}}\n.conversion{margin:18px 0}.conversion .metric{padding:13px}.conversion .metrics{grid-template-columns:repeat(auto-fit,minmax(130px,1fr))}.conversion table{border-collapse:collapse;width:100%;font-size:13px}.conversion th,.conversion td{padding:9px;border-bottom:1px solid var(--line);text-align:right}.conversion th:first-child,.conversion td:first-child{text-align:left}.table-scroll{overflow:auto}.sold{background:#dcefd9;color:#326a24}.reported{background:#dcecfb;color:#226299}.awaiting{background:#fff0d7;color:#88571c}.conversion .filters label{display:grid;gap:5px;font-size:12px;color:var(--muted)}.conversion input{max-width:150px}.navtabs{display:flex;gap:8px;flex-wrap:wrap;margin:16px 0}.navtabs button.active{background:var(--navy);color:white}[hidden]{display:none!important}</style></head><body><header><div class=\"bar\"><div class=\"brand\"><img src=\"/logo.webp\" alt=\"Lagoa\">Gestão de bloqueios</div><a href=\"/\">Painel do operador</a></div></header><main><section class=\"hero\"><h1>Central de solicitações</h1><p>Analise as solicitações dos operadores e controle a disponibilidade em tempo real.</p></section><nav class=\"navtabs\"><button id=\"tabOps\" class=\"active\">Solicitações e histórico</button><button id=\"tabConv\">Controle de conversão</button></nav><section id=\"conversion\" class=\"panel conversion\" hidden><div class=\"top\"><h2>Controle de conversão de bloqueios</h2><small>Por mês da aprovação</small></div><div class=\"filters\"><label>Mês de aprovação<input id=\"convMonth\" type=\"month\"></label><label>Hotel<select id=\"convHotel\"><option value=\"\">Todos</option><option>LAGOA JARDINS</option><option>LAGOA ECO TOWERS</option></select></label><label>Alerta após (min)<input id=\"warnMinutes\" type=\"number\" min=\"1\" max=\"1440\" value=\"30\"></label><label>Prazo excedido (min)<input id=\"lateMinutes\" type=\"number\" min=\"1\" max=\"10080\" value=\"60\"></label></div><p class=\"hint\">Prazos salvos neste navegador. Apenas sinalização, sem liberação automática. Conversão = vendidos ÷ aprovações classificadas, incluindo reservas e não vendidos; registros antigos não classificados ficam separados.</p><div class=\"metrics\" id=\"convMetrics\"></div><div class=\"table-scroll\"><table><thead><tr><th>Consultor</th><th>Aprovados</th><th>Vendidos</th><th>Aguardando</th><th>Informados</th><th>Não vendidos</th><th>Antigos</th><th>Conversão</th></tr></thead><tbody id=\"convRows\"></tbody></table></div></section><div id=\"operations\"><div class=\"metrics\"><div class=\"metric\"><small>Aguardando análise</small><b id=\"pending\">—</b></div><div class=\"metric\"><small>Aprovações ativas</small><b id=\"approved\">—</b></div><div class=\"metric\"><small>Recusadas</small><b id=\"rejected\">—</b></div><div class=\"metric\"><small>Liberadas novamente</small><b id=\"released\">—</b></div></div><section class=\"panel audit-panel\" id=\"auditPanel\"><div class=\"audit-head\"><div><h2>Conferência de pendências da planilha</h2><p class=\"hint\">Cruza as aprovações com o status real na planilha original, inclusive as datas já passadas.</p></div><button id=\"auditCheck\" class=\"audit-button\">Verificar pendências <span class=\"audit-count\" id=\"auditBadge\">—</span></button></div><div class=\"audit-stats\"><div class=\"audit-stat\"><small>Aprovações</small><b id=\"auditTotal\">—</b></div><div class=\"audit-stat alert\"><small>Preenchimento pendente</small><b id=\"auditPending\">—</b></div><div class=\"audit-stat alert\"><small>Divergências</small><b id=\"auditDivergent\">—</b></div><div class=\"audit-stat\"><small>Status preenchido</small><b id=\"auditFilled\">—</b></div></div><div id=\"auditBanner\" class=\"audit-banner unknown\" role=\"status\" aria-live=\"polite\">Aguardando conferência da planilha.</div><small id=\"auditTime\">Sem conferência confirmada.</small><div class=\"audit-hidden\" id=\"auditDetails\" hidden><div class=\"top\" style=\"margin:16px 0 8px\"><strong>Itens que exigem atenção</strong><button id=\"auditHide\">Ocultar detalhes</button></div><div id=\"auditEntries\" class=\"audit-entries\"></div></div></section><section class=\"panel\"><div class=\"top\"><div><h2>Solicitações de bloqueio</h2><small id=\"sync\">Carregando...</small></div><button id=\"reload\" class=\"primary\">↻ Atualizar</button></div><p class=\"hint\">A aprovação grava Nome/Aguardando Venda (F) e a data original da solicitação (G). A confirmação grava Nome/Venda Efetuada (F) e a data da venda (H), preservando a data da solicitação. Desfazer venda limpa H e retorna a Aguardando Venda, preservando G. Liberações de não vendidos limpam F, G e H e devolvem a disponibilidade. Registros antigos exigem classificação.</p><div id=\"writeStatus\" class=\"notice\" role=\"status\">Verificando configuração de escrita...</div><div id=\"syncResult\" class=\"notice\" role=\"status\" hidden></div><div class=\"filters\"><select id=\"filter\"><option value=\"pending\">Pendentes</option><option value=\"\">Todas</option><option value=\"approved\">Todas aprovadas</option><option value=\"awaiting\">Aguardando venda</option><option value=\"reported\">Venda informada</option><option value=\"sold\">Vendidos</option><option value=\"legacy\">Conferir antigos</option><option value=\"rejected\">Recusadas</option><option value=\"released\">Liberadas</option></select><input id=\"search\" placeholder=\"Buscar operador, hotel, UH ou protocolo\"><a href=\"https://docs.google.com/spreadsheets/d/1-I2yOlG8rv3kA0Rkr9yXvmUx3QZrgXuJBvzSORyeDh8/edit?gid=869713693\" target=\"_blank\" rel=\"noopener\">Abrir planilha da gestão</a></div><div id=\"error\" class=\"notice\" hidden></div><div id=\"list\" class=\"list\"></div></section></div><footer>Grupo Lagoa · Área exclusiva da gestão · Atualização automática a cada 20 segundos</footer></main><dialog id=\"decision\"><form id=\"form\"><h2 id=\"decisionTitle\">Analisar solicitação</h2><p id=\"decisionInfo\"></p><label for=\"reason\">Justificativa <span id=\"requiredLabel\"></span></label><textarea id=\"reason\" maxlength=\"500\"></textarea><label id=\"confirmWrap\" hidden><input type=\"checkbox\" id=\"confirmSource\"> Confirmo que o bloqueio já preenchido na planilha pertence a esta solicitação.</label><p class=\"notice\" id=\"decisionError\" hidden></p><div class=\"actions\"><button type=\"button\" id=\"cancel\">Cancelar</button><button type=\"submit\" id=\"submit\" class=\"primary\">Confirmar</button></div></form></dialog><dialog id=\"saleDialog\"><form id=\"saleForm\"><h2 id=\"saleTitle\"></h2><p id=\"saleInfo\"></p><label id=\"saleDateWrap\">Data real da venda<input type=\"date\" id=\"saleDate\"></label><label>Observação / justificativa<textarea id=\"saleNote\" maxlength=\"500\"></textarea></label><p id=\"saleError\" class=\"notice\" hidden></p><div class=\"actions\"><button type=\"button\" id=\"saleCancel\">Cancelar</button><button type=\"submit\" class=\"approve\">Confirmar</button></div></form></dialog><script>\nconst $=x=>document.getElementById(x);let rows=[],sourceOk=false,busy=false,choice=null,checkedAt=null,writeConfigured=false;const labels={pending:'Pendente',approved:'Aprovada',rejected:'Recusada',released:'Liberada'};const fmt=s=>s?s.split('-').reverse().join('/'):'—';const dt=s=>s?new Date(s).toLocaleString('pt-BR',{timeZone:'America/Sao_Paulo'}):'—';\nlet saleChoice=null;\nconst localDay=()=>new Intl.DateTimeFormat('sv-SE',{timeZone:'America/Sao_Paulo',year:'numeric',month:'2-digit',day:'2-digit'}).format(new Date());\nconst retention=r=>Math.max(0,Math.floor((Date.now()-new Date(r.decided_at).getTime())/60000));\nfunction limits(){const warn=Math.max(1,Number($('warnMinutes').value)||30);return [warn,Math.max(warn+1,Number($('lateMinutes').value)||60)]}\nfunction retentionLabel(r){const [w,l]=limits(),m=retention(r);return m>=l?'Prazo excedido':m>=w?'Atenção':'Dentro do prazo'}\nfunction renderConversion(){const month=$('convMonth').value,hotel=$('convHotel').value;const data=rows.filter(r=>!r.is_test&&['approved','released'].includes(r.status)&&r.decided_at&&(!hotel||r.hotel===hotel)&&(!month||new Intl.DateTimeFormat('sv-SE',{timeZone:'America/Sao_Paulo',year:'numeric',month:'2-digit'}).format(new Date(r.decided_at))===month));\nconst tally=rs=>{const a={total:rs.length,sold:0,awaiting:0,reported:0,released:0,legacy:0,late:0};for(const r of rs){if(r.status==='released')a.released++;else if(r.sale_state==='sold')a.sold++;else if(r.sale_state==='awaiting'||r.sale_state==='reported'){a[r.sale_state]++;if(retention(r)>=limits()[1])a.late++}else a.legacy++}const denom=a.total-a.legacy;a.rate=denom?(100*a.sold/denom).toLocaleString('pt-BR',{maximumFractionDigits:1})+'%':'—';return a};\nconst a=tally(data);$('convMetrics').replaceChildren();for(const [k,v] of [['Aprovados',a.total],['Vendidos',a.sold],['Aguardando',a.awaiting],['Venda informada',a.reported],['Não vendidos',a.released],['Conferir antigos',a.legacy],['Prazo excedido',a.late],['Conversão',a.rate]]){const box=node('div',undefined,'metric');box.append(node('small',k),node('b',String(v)));$('convMetrics').append(box)}\nconst groups=new Map();for(const r of data){const k=r.operator_name.trim().replace(/\\s+/g,' ').toUpperCase();if(!groups.has(k))groups.set(k,[]);groups.get(k).push(r)}$('convRows').replaceChildren();for(const [name,rs] of [...groups].sort((a,b)=>b[1].length-a[1].length)){const t=tally(rs),tr=node('tr');for(const v of [name,t.total,t.sold,t.awaiting,t.reported,t.released,t.legacy,t.rate])tr.append(node('td',String(v)));$('convRows').append(tr)}}\nfunction openSale(r,state){saleChoice={r,state};$('saleTitle').textContent=state==='reverse'?'Desfazer venda confirmada':state==='sold'?'Confirmar venda':'Classificar como aguardando venda';$('saleInfo').textContent=r.operator_name+' · '+r.hotel+' · '+(r.localizer||'')+' · '+fmt(r.check_in)+(state==='reverse'?' · A coluna H será limpa; F voltará a Aguardando Venda e G será mantida. A unidade continuará reservada.':'');$('saleDateWrap').hidden=state!=='sold';$('saleDate').required=state==='sold';$('saleDate').value=localDay();$('saleDate').max=localDay();$('saleNote').value='';$('saleNote').required=state==='reverse'||(state==='awaiting'&&!r.sale_state);$('saleError').hidden=true;$('saleDialog').showModal()}\n$('saleCancel').onclick=()=>$('saleDialog').close();$('saleForm').onsubmit=async e=>{e.preventDefault();const btn=e.currentTarget.querySelector('[type=submit]');btn.disabled=true;try{const r=await fetch('/admin/api/venda',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ticket:saleChoice.r.id,state:saleChoice.state,saleDate:$('saleDate').value,note:$('saleNote').value}),signal:AbortSignal.timeout(120000)});const v=await r.json();if(!r.ok)throw Error(v.error);$('saleDialog').close();$('syncResult').hidden=false;$('syncResult').textContent=v.message+' '+(v.sheetSync?.ok?'': 'Sincronização pendente: ')+(v.sheetSync?.message||'');await load()}catch(e){$('saleError').hidden=false;$('saleError').textContent=e.message}finally{btn.disabled=false}};\n$('tabOps').onclick=()=>{$('operations').hidden=false;$('conversion').hidden=true;$('tabOps').classList.add('active');$('tabConv').classList.remove('active')};$('tabConv').onclick=()=>{$('operations').hidden=true;$('conversion').hidden=false;$('tabConv').classList.add('active');$('tabOps').classList.remove('active');renderConversion()};\nfor(const key of ['warnMinutes','lateMinutes']){try{const v=localStorage.getItem('lagoa-'+key);if(v)$ (key).value=v}catch(e){}$(key).onchange=()=>{try{localStorage.setItem('lagoa-'+key,$(key).value)}catch(e){}render()}}\n$('convMonth').onchange=renderConversion;$('convHotel').onchange=renderConversion;\nfunction node(tag,text,cls){const el=document.createElement(tag);if(text!==undefined)el.textContent=text;if(cls)el.className=cls;return el}\nconst auditSheet='https://docs.google.com/spreadsheets/d/1-I2yOlG8rv3kA0Rkr9yXvmUx3QZrgXuJBvzSORyeDh8/edit#gid=869713693';\nconst auditLabels={legacy:'Registro antigo: confirmar venda ou regularizar como reservado',date_pending:'Data de solicitação ou venda pendente',date_manual:'Datas divergentes: verificar manualmente',pending:'Status ou datas pendentes/divergentes: conferir sincronização',partial:'Registros repetidos: parte dos status está em branco',missing:'Localizador ou período não encontrado na origem',divergent:'Tipo de UH ou dados divergentes: conferir origem'};\nconst auditPendingStates=new Set(['pending','partial','date_pending','date_manual']);\nfunction renderAudit(){\n $('writeStatus').textContent=writeConfigured?'Gravação automática configurada. A confirmação de escrita ocorre em cada aprovação, venda e liberação.':'Gravação automática ainda não autorizada no Google. A aprovação será preservada; confira as pendências.';\n const approvals=rows.filter(r=>r.status==='approved'),issues=approvals.filter(r=>auditLabels[r.audit?.state]),pending=issues.filter(r=>auditPendingStates.has(r.audit.state)),divergent=issues.filter(r=>!auditPendingStates.has(r.audit.state)),filled=approvals.filter(r=>r.audit?.state==='filled');\n $('auditTotal').textContent=checkedAt?approvals.length:'—';$('auditPending').textContent=sourceOk&&checkedAt?pending.length:'—';$('auditDivergent').textContent=sourceOk&&checkedAt?divergent.length:'—';$('auditFilled').textContent=sourceOk&&checkedAt?filled.length:'—';\n $('auditBadge').textContent=sourceOk&&checkedAt?issues.length:'—';$('auditPanel').classList.toggle('has-issues',sourceOk&&issues.length>0);$('auditEntries').replaceChildren();\n const banner=$('auditBanner');banner.className='audit-banner';\n if(!sourceOk||!checkedAt){banner.classList.add('unknown');banner.textContent='Não foi possível confirmar a planilha original. As pendências não podem ser verificadas neste momento.';$('auditTime').textContent='Sem conferência confirmada.';return;}\n $('auditTime').textContent='Última conferência: '+dt(checkedAt)+' · atualização automática a cada 20 segundos com o painel aberto.';\n if(issues.length){banner.classList.add('alert');banner.textContent=issues.length+' solicitação(ões) aprovada(s) exigem atenção: '+pending.length+' com preenchimento pendente e '+divergent.length+' com divergência. Clique em Verificar pendências para abrir a lista.'}\n else{banner.textContent='Nenhuma pendência encontrada nas '+approvals.length+' aprovações verificadas.'}\n if(!issues.length){$('auditEntries').append(node('div','Nenhuma pendência de preenchimento ou divergência identificada.','empty'));return}\n const ordered=[...issues].sort((a,b)=>(auditPendingStates.has(b.audit.state)?1:0)-(auditPendingStates.has(a.audit.state)?1:0)||a.check_in.localeCompare(b.check_in)||String(a.decided_at||'').localeCompare(String(b.decided_at||'')));\n for(const r of ordered){\n  const entry=node('article',undefined,'audit-entry'),a=node('div'),b=node('div'),c=node('div');\n  a.append(node('strong',r.operator_name),node('p',r.hotel+' · UH '+r.uhType),node('p',fmt(r.check_in)+' a '+fmt(r.check_out)),node('small','Aprovado em '+dt(r.decided_at)));\n  b.append(node('p',auditLabels[r.audit.state],'warn'),node('p','Localizador: '+(r.localizer||'Não encontrado')),node('small','Protocolo: '+r.id.toUpperCase()));\n  const cells=r.audit.cells||[];\n  if(cells.length){for(const cell of cells){const link=node('a','Abrir '+cell.cell,'cell-link');link.href=auditSheet+'&range='+encodeURIComponent(cell.cell);link.target='_blank';link.rel='noopener';c.append(link,node('p',(cell.status?'Status: '+cell.status:'Status em branco')+' · Solicitação: '+(cell.requestDate||'em branco')+' · Venda: '+(cell.saleDate||'em branco'),'cell-status'));}}\n  else{const link=node('a','Abrir planilha','cell-link');link.href=auditSheet;link.target='_blank';link.rel='noopener';c.append(link);}\n  if(writeConfigured&&['pending','date_pending'].includes(r.audit.state)&&r.audit.cells.length===1){const retry=node('button','Sincronizar com a planilha','primary');retry.onclick=()=>syncOne(r,retry);c.append(retry);}\n  if(r.localizer){const btn=node('button','Copiar localizador');btn.onclick=async()=>{try{await navigator.clipboard.writeText(r.localizer);btn.textContent='Copiado!'}catch{btn.textContent='Não foi possível copiar'}};const actions=node('div',undefined,'actions');actions.append(btn);c.append(actions)}\n  entry.append(a,b,c);$('auditEntries').append(entry)\n }\n}\nfunction render(){renderConversion();renderAudit();for(const k of Object.keys(labels))$(k).textContent=rows.filter(r=>r.status===k).length;const s=$('search').value.trim().toLowerCase(),f=$('filter').value;const result=rows.filter(r=>(!f||f===r.status||(r.status==='approved'&&f===(r.sale_state||'legacy')))&&(!s||[r.operator_name,r.hotel,r.uhType,r.id,r.localizer||''].join(' ').toLowerCase().includes(s)));$('list').replaceChildren();if(!result.length){$('list').append(node('div','Nenhuma solicitação neste filtro.','empty'));return}\nfor(const r of result){const item=node('article',undefined,'item'),a=node('div'),b=node('div'),c=node('div');a.append(node('h3',r.operator_name),node('p',r.hotel+' · UH '+r.uhType),node('p',fmt(r.check_in)+' a '+fmt(r.check_out)),node('small','Solicitado em '+dt(r.created_at)));b.append(node('span',r.status==='approved'?({awaiting:'Aguardando venda',reported:'Venda informada',sold:'Vendido',legacy:'Conferir registro antigo'})[r.sale_state||'legacy']:labels[r.status], 'chip '+(r.sale_state||r.status)),node('p','Localizador: '+(r.localizer||'Não localizado na origem')),node('small','Protocolo: '+r.id.toUpperCase()));if(r.decided_at)b.append(node('p','Decisão: '+dt(r.decided_at)));if(r.sale_reported_at)b.append(node('p','Venda informada: '+dt(r.sale_reported_at)));if(r.sold_at)b.append(node('p','Venda em '+fmt(r.sale_date)+' · confirmada '+dt(r.sold_at)));if(r.sale_note)b.append(node('p','Observação comercial: '+r.sale_note));if(r.is_test)b.append(node('p','Registro de teste — fora dos indicadores','hint'));for(const e of (r.sale_reversals||[])){b.append(node('p','Venda estornada: '+fmt(e.sale_date)+' · Estorno em '+dt(e.reversed_at)+' · Motivo: '+e.reason,'hint'));}if(r.status==='approved'&&['awaiting','reported'].includes(r.sale_state))b.append(node('p','Retenção: '+retention(r)+' min · '+retentionLabel(r),'hint'));if(r.reason)b.append(node('p','Motivo: '+r.reason));if(r.released_at)b.append(node('p','Liberado em: '+dt(r.released_at)));if(r.release_reason)b.append(node('p','Motivo da liberação: '+r.release_reason));\nif(sourceOk&&r.sourceFound)c.append(node('p',r.audit?.state==='partial'?'Status: preenchimento parcial':r.sourceAvailable?'Status: em branco':'Status: preenchido','hint'));else c.append(node('p','Origem não confirmada','hint'));\nif(r.uhChanged)c.append(node('p','Atenção: UH alterada na origem para '+r.sourceUhType+'. Confira antes de decidir.','notice'));if(r.status==='approved'&&auditLabels[r.audit?.state])c.append(node('p',auditLabels[r.audit.state],'notice'));\nconst buttons=node('div',undefined,'actions');const add=(name,st,cls)=>{const x=node('button',name,cls);x.onclick=()=>openDecision(r,st);if(st==='approved'&&(!sourceOk||!r.sourceFound||r.uhChanged))x.disabled=true;buttons.append(x)};\nif(r.status==='pending'){add('Aprovar / reservar','approved','approve');add('Recusar','rejected','reject')}if(r.status==='approved'&&r.sale_state==='sold'){const undo=node('button','Desfazer venda / voltar a aguardar','reject');undo.onclick=()=>openSale(r,'reverse');buttons.append(undo);}if(r.status==='approved'&&r.sale_state!=='sold'){const sold=node('button','Confirmar venda','approve');sold.onclick=()=>openSale(r,'sold');buttons.append(sold);if(!r.sale_state||r.sale_state==='reported'){const hold=node('button',r.sale_state==='reported'?'Voltar a aguardar':'Regularizar: não vendido','primary');hold.onclick=()=>openSale(r,'awaiting');buttons.append(hold)}add('Liberar / não vendido','released','reject');}c.append(buttons);item.append(a,b,c);$('list').append(item)}}\nasync function load(){if(busy)return;busy=true;$('reload').disabled=true;$('auditCheck').disabled=true;try{const r=await fetch('/admin/api/solicitacoes',{cache:'no-store',signal:AbortSignal.timeout(40000)});const v=await r.json();if(!r.ok)throw Error(v.error||'Falha de conexão');rows=v.rows;sourceOk=v.sourceOk;checkedAt=v.checkedAt||null;writeConfigured=!!v.writeConfigured;$('sync').textContent='Última consulta: '+dt(new Date().toISOString());$('error').hidden=sourceOk;$('error').textContent='A planilha original está indisponível. Aprovações bloqueadas até a conexão ser restabelecida.';render()}catch(e){rows=[];sourceOk=false;checkedAt=null;writeConfigured=false;render();$('error').hidden=false;$('error').textContent=e.message;$('sync').textContent='Sem dados confirmados'}finally{busy=false;$('reload').disabled=false;$('auditCheck').disabled=false}}\nasync function syncOne(r,btn){btn.disabled=true;try{const res=await fetch('/admin/api/sincronizar',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ticket:r.id}),signal:AbortSignal.timeout(120000)});const v=await res.json();$('syncResult').hidden=false;$('syncResult').textContent=v.message||v.error||'Não foi possível sincronizar.';await load();}catch(e){$('syncResult').hidden=false;$('syncResult').textContent='Não foi possível confirmar a sincronização. Confira a origem.'}finally{btn.disabled=false}}\nfunction openDecision(r,st){choice={r,st};$('decisionTitle').textContent=({approved:'Aprovar e reservar bloqueio',rejected:'Recusar solicitação',released:'Liberar bloqueio novamente'})[st];$('decisionInfo').textContent=r.operator_name+' · '+r.hotel+' · UH '+r.uhType+' · '+fmt(r.check_in)+' a '+fmt(r.check_out)+(st==='released'?' · Confirme que NÃO houve venda. O sistema limpará as colunas F, G e H correspondentes e devolverá a unidade ao painel. Divergências bloqueiam a liberação.':'');$('reason').value='';$('reason').required=st!=='approved';$('requiredLabel').textContent=st==='approved'?'(opcional)':'(obrigatória)';$('confirmWrap').hidden=!(st==='approved'&&r.sourceAvailable===false);$('confirmSource').checked=false;$('decisionError').hidden=true;$('decision').showModal()}\n$('form').onsubmit=async e=>{e.preventDefault();if(!choice)return;$('submit').disabled=true;$('cancel').disabled=true;try{const r=await fetch('/admin/api/decidir',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({ticket:choice.r.id,status:choice.st,reason:$('reason').value.trim(),confirmSource:$('confirmSource').checked}),signal:AbortSignal.timeout(120000)});const v=await r.json();if(!r.ok)throw Error(v.error);$('decision').close();if(v.sheetSync){$('syncResult').hidden=false;$('syncResult').textContent=(v.status==='released'?'Liberação registrada. ':v.sheetSync.ok?'Aprovação registrada. ':'Aprovação registrada, mas há pendência. ')+v.sheetSync.message;}await load()}catch(e){$('decisionError').hidden=false;$('decisionError').textContent=e.message||'Não foi possível concluir'}finally{$('submit').disabled=false;$('cancel').disabled=false}};\n$('cancel').onclick=()=>$('decision').close();$('filter').onchange=render;$('search').oninput=render;$('reload').onclick=load;$('auditCheck').onclick=async()=>{$('auditDetails').hidden=false;await load();$('auditDetails').scrollIntoView({behavior:'smooth',block:'nearest'})};$('auditHide').onclick=()=>$('auditDetails').hidden=true;load();setInterval(load,20000);\n</script></body></html>"

class Handler(BaseHTTPRequestHandler):
    def log_message(self,format,*args): pass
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
    def sendjson(self,status,body): self.send(status,json.dumps(body,ensure_ascii=False),"application/json; charset=utf-8")
    def admin_auth(self):
        if not ADMIN_PASSWORD: return False
        try:
            header=self.headers.get("Authorization","")
            if not header.startswith("Basic "): return False
            value=base64.b64decode(header[6:],validate=True)
            return hmac.compare_digest(value,(ADMIN_USER+":"+ADMIN_PASSWORD).encode())
        except Exception: return False
    def guard(self):
        if self.admin_auth(): return True
        self.send(401,"Acesso exclusivo da gestão.",extra={"WWW-Authenticate":'Basic realm="Gestão Lagoa", charset="UTF-8"'})
        return False
    def getbody(self):
        try:
            n=int(self.headers.get("Content-Length","0"))
            if not 0<n<=8192 or self.headers.get("Content-Type","").split(";")[0]!="application/json": raise ValueError()
            origin=self.headers.get("Origin")
            if origin and origin!="https://lagoa-central-bloqueios.onrender.com": raise ValueError()
            value=json.loads(self.rfile.read(n))
            if not isinstance(value,dict): raise ValueError()
            return value
        except Exception: raise AppError(400,"Solicitação inválida.")
    def do_GET(self):
        path=urllib.parse.urlsplit(self.path).path
        try:
            if path=="/health": return self.send(200,"ok")
            if path=="/admin": return self.send(302,"",extra={"Location":"/admin/"})
            if path=="/admin/":
                if self.guard(): return self.send(200,ADMIN_HTML,"text/html; charset=utf-8")
                return
            if path=="/admin/api/solicitacoes":
                if self.guard(): return self.sendjson(200,admin_list())
                return
            if path=="/api/disponibilidade": return self.sendjson(200,availability())
            if path=="/logo.webp":
                return self.send(200,base64.b64decode((HERE/"logo.b64").read_text()),"image/webp")
            if path=="/": return self.send(200,operator_page(),"text/html; charset=utf-8")
            return self.send(404,"Página não encontrada")
        except AppError as e: return self.sendjson(e.status,{"error":e.message})
        except Exception: return self.sendjson(503,{"error":"Não foi possível atualizar a disponibilidade."})
    def do_POST(self):
        path=urllib.parse.urlsplit(self.path).path
        try:
            if path=="/api/solicitar": return self.sendjson(201,submit(self.getbody()))
            if path=="/api/informar-venda": return self.sendjson(200,sale_report(self.getbody()))
            if path=="/admin/api/venda":
                if self.guard(): return self.sendjson(200,admin_sale(self.getbody()))
                return
            if path=="/admin/api/sincronizar":
                if self.guard(): return self.sendjson(200,retry_sheet(self.getbody()))
                return
            if path=="/admin/api/decidir":
                if self.guard(): return self.sendjson(200,admin_decide(self.getbody()))
                return
            return self.send(404,"Página não encontrada")
        except AppError as e: return self.sendjson(e.status,{"error":e.message})
        except Exception: return self.sendjson(503,{"error":"Não foi possível concluir. Atualize e tente novamente."})

def verify_three_columns():
    try:
        # Synthetic cases exercise the state transitions without touching any real booking.
        sample={"operator_name":"Gustavo","created_at":"2026-12-19T20:00:00+00:00","decided_at":"2026-12-20T02:00:00+00:00","sale_state":"awaiting"}
        request=date(2026,12,19); sale=date(2026,12,21)
        stamp={"numberValue":(request-date(1899,12,30)).days}
        wait={"stringValue":"Gustavo/Aguardando Venda"}
        assert commercial_targets(sample,{},{},{})==("Gustavo/Aguardando Venda",request,None)
        assert commercial_targets(sample,wait,stamp,{},release=True)==("",None,None)
        confirmed={**sample,"sale_state":"sold","sale_date":sale.isoformat()}
        assert commercial_targets(confirmed,wait,stamp,{})==("Gustavo/Venda Efetuada",request,sale)
        assert commercial_targets(confirmed,{"stringValue":"Gustavo/Venda Efetuada"},stamp,{"numberValue":(sale-date(1899,12,30)).days},reverse_sale=True)==("Gustavo/Aguardando Venda",request,None)
        for row,st,g,h,rel in [(sample,{"stringValue":"CANCELADA"},{},{},False),(sample,wait,stamp,{"numberValue":1},True),(confirmed,wait,stamp,{},True),(sample,{"formulaValue":"=1"},{},{},False)]:
            try: commercial_targets(row,st,g,h,release=rel)
            except ValueError: pass
            else: raise AssertionError("Proteção não acionada")
        print("Teste de regras F/G/H: aprovado (sem gravação)",flush=True)
        source,invalid=slots(force=True)
        print("Leitura planilha F/G/H confirmada; unidades="+str(len(source))+"; inconsistentes="+str(invalid),flush=True)
    except Exception as exc:
        print("Validação F/G/H falhou: "+type(exc).__name__,flush=True)

def undo_configured_test():
    ticket=os.environ.get("UNDO_TEST_TICKET","").strip()
    if not UUID_RE.fullmatch(ticket): return
    try:
        with API_LOCK:
            row=next((r for r in active_requests() if r["id"]==ticket and r["status"]=="approved"),None)
            if not row:
                print("Estorno do teste: não há aprovação ativa para desfazer",flush=True)
                return
            if row.get("sale_state")=="sold":
                reverse_confirmed_sale(ticket,"Estorno de venda de teste solicitado pelo gestor")
            admin_decide({"ticket":ticket,"status":"released","reason":"Devolução da unidade de teste solicitada pelo gestor"})
            print("Estorno do teste: venda desfeita e unidade devolvida",flush=True)
    except AppError as exc:
        print("Estorno do teste pendente: "+exc.message,flush=True)
    except Exception as exc:
        print("Estorno do teste pendente: "+type(exc).__name__,flush=True)

def run_configured_sync_test():
    ticket=os.environ.get("SYNC_TEST_TICKET","").strip()
    if not UUID_RE.fullmatch(ticket): return
    with API_LOCK:
        try:
            history=api("list",active=False)["rows"]
            if any(r["id"]==ticket for r in history):
                print("Teste integral: protocolo já utilizado; não repetir",flush=True)
                return
            source,invalid=slots(force=True)
            counts=Counter(audit_request(r,source.get(r["slot_key"]),True)["state"] for r in history if r["status"]=="approved")
            print("Auditoria aprovações ativas: "+json.dumps(dict(counts),ensure_ascii=False),flush=True)
            matches=[(k,v) for k,v in source.items() if v["localizer"]=="739553" and v["checkIn"]=="2026-12-23" and v["checkOut"]=="2026-12-28" and v["hotel"]=="LAGOA JARDINS" and v["uhType"]=="2Q"]
            if len(matches)!=1: raise RuntimeError("unidade não localizada")
            key,slot=matches[0]
            if not slot["available"] or len(slot["sourceCells"])!=1 or any(r["slot_key"]==key for r in history if r["status"] in ("pending","approved")):
                print("Teste integral cancelado: unidade não está livre",flush=True)
                return
            if date.fromisoformat(slot["checkIn"])<datetime.now(TZ).date(): raise RuntimeError("período expirado")
            name="TESTE SINCRONIZACAO"
            def verify(state,expected_status,expected_g,expected_h):
                all_rows=api("list",active=False)["rows"]
                row=next(r for r in all_rows if r["id"]==ticket)
                if not row["is_test"] or (row["status"],row.get("sale_state"))!=state: raise RuntimeError("estado do banco divergente")
                live,_=slots(force=True)
                cell=live[key]["sourceCells"][0]
                if (cell["status"],cell["requestDate"],cell["saleDate"])!=(expected_status,expected_g,expected_h): raise RuntimeError("campos F/G/H divergentes")
                return row
            def require_sync(result):
                if not result.get("sheetSync",{}).get("ok"): raise RuntimeError("sincronização não confirmada")
            created=api("create",row={"id":ticket,"slot_key":key,"operator_name":name,"hotel":slot["hotel"],"check_in":slot["checkIn"],"check_out":slot["checkOut"],"uh_type":slot["uhType"],"is_test":True})["row"]
            if not created.get("is_test"): raise RuntimeError("teste sem classificação")
            day=event_day(created["created_at"]).strftime("%d/%m/%Y")
            verify(("pending",None),"","","")
            print("Teste integral 1/5: solicitação registrada, F/G/H vazios",flush=True)
            require_sync(admin_decide({"ticket":ticket,"status":"approved","reason":"Teste controlado de sincronização"}))
            verify(("approved","awaiting"),name+"/Aguardando Venda",day,"")
            print("Teste integral 2/5: aprovação, F/G preenchidas e H vazia",flush=True)
            sale_report({"ticket":ticket,"operator":name})
            verify(("approved","reported"),name+"/Aguardando Venda",day,"")
            today=datetime.now(TZ).date()
            require_sync(admin_sale({"ticket":ticket,"state":"sold","saleDate":today.isoformat(),"note":"Venda de teste controlado"}))
            verify(("approved","sold"),name+"/Venda Efetuada",day,today.strftime("%d/%m/%Y"))
            print("Teste integral 3/5: venda informada e confirmada, F/G/H corretas",flush=True)
            require_sync(reverse_confirmed_sale(ticket,"Estorno de teste de sincronização"))
            verify(("approved","awaiting"),name+"/Aguardando Venda",day,"")
            print("Teste integral 4/5: estorno, H limpa e G preservada",flush=True)
            require_sync(admin_decide({"ticket":ticket,"status":"released","reason":"Encerramento do teste de sincronização"}))
            final=verify(("released","awaiting"),"","","")
            live,_=slots(force=True)
            assert live[key]["available"] and not any(r["slot_key"]==key for r in active_requests())
            assert len(final.get("sale_reversals") or [])==1
            print("Teste integral 5/5: liberação, F/G/H vazias, unidade disponível e histórico preservado",flush=True)
        except Exception as exc:
            print("Teste integral falhou: "+type(exc).__name__,flush=True)
            # Only clean the dedicated test ticket. Never modify a real request.
            try:
                row=next((r for r in active_requests() if r["id"]==ticket and r.get("is_test") and r["operator_name"]=="TESTE SINCRONIZACAO"),None)
                if row:
                    if row["status"]=="pending":
                        admin_decide({"ticket":ticket,"status":"rejected","reason":"Limpeza após teste incompleto"})
                    elif row["status"]=="approved":
                        if row.get("sale_state")=="sold": reverse_confirmed_sale(ticket,"Limpeza após teste incompleto")
                        admin_decide({"ticket":ticket,"status":"released","reason":"Limpeza após teste incompleto"})
                    print("Teste integral: limpeza de contingência concluída",flush=True)
            except Exception as cleanup:
                print("Teste integral: limpeza pendente; "+type(cleanup).__name__,flush=True)

if __name__=="__main__":
    threading.Thread(target=verify_three_columns,daemon=True).start()
    if os.environ.get("SYNC_TEST_TICKET"):
        threading.Thread(target=run_configured_sync_test,daemon=True).start()
    if os.environ.get("UNDO_TEST_TICKET"):
        threading.Thread(target=undo_configured_test,daemon=True).start()
    ThreadingHTTPServer(("0.0.0.0",int(os.environ.get("PORT","10000"))),Handler).serve_forever()
