// Public-facing projection: no client identifiers, free text or original row numbers.
const known={
consultant:['ANTONIO','HIGOR','HUGO','LINAYRA','LUIZ EDUARDO','MILENA'],
segment:['SALA DE RELACIONAMENTO','SR TÍTULO'],
hotel:['LAGOA ECO TOWERS','LAGOA JARDINS'],
room:['SALA CN','SALA ECO TOWERS','SALA JARDINS','SALA LAGOA QUENTE','SALA TIME SHARE'],
origin:['AGENCIA','BANCOBRAS','BOOKING','CENTRAL DE RESERVAS','CLUBE BANCOBRAS','CONVIDADO DE PROPRIETARIO','CONVIDADO DE TIME SHARE','CONVIDADO TIME SHARE','DIROMA','ILHAS DO LAGO','INTEGRAÇÃO OMNIBEES','MANAS TOUR','MANASTOUR','OPERADORA','POS - VENDAS','SITE OMNIBEES'],
confirmation:['DESISTÊNCIA','ENCAMINHADO CAPTAÇÃO','NOSHOW','OK'],
qualification:['SIM','NÃO','NAO','SIN','SM'],
enterprise:['ECO TOWERS','JARDINS'],
product:['01 SEMANA ALTA','01 SEMANA OURO','01 SEMANA PRATA','02 SEMANAS OURO','02 SEMANAS OURO/PRATA','02 SEMANAS PRATA','03 SEMANAS OURO','03 SEMANAS OURO/PRATA','REQUERIMENTO OK'],
};
export function publicRecord(r){const {row,...p}=r;for(const [k,v] of Object.entries(known))if(p[k]!=='NÃO INFORMADO'&&!v.includes(p[k]))p[k]='OUTROS / REVISAR';if(p.sold)p.result='CONVERTIDO';if(p.origin==='CONVIDADO TIME SHARE')p.origin='CONVIDADO DE TIME SHARE';if(p.origin==='MANASTOUR')p.origin='MANAS TOUR';if(p.qualification==='SIN'||p.qualification==='SM')p.qualification='OUTROS / REVISAR';return p}
