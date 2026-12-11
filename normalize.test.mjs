import test from 'node:test';import assert from 'node:assert/strict';import {date,money,gift,normalize} from './normalize.mjs';
test('dates',()=>{assert.equal(date(46367),'2026-12-11');assert.equal(date('11/12/2026 - 09:00'),'2026-12-11');assert.equal(date('31/02/2026'),'')});
test('currency',()=>assert.equal(money('R$ 58.990,00'),58990));
test('gift',()=>{assert.equal(gift('DIÁRIAS DE RETORNO').units,null);assert.equal(gift('2 JANTARES + 1 CHD').units,3)});
test('status',()=>{let r=normalize([46367,'','OPERADOR','','SIM','SR TITULO'],[],['HOTEL','11/12/2026 - 09:00','OK','SEM BRINDE','COMPARECERAM','SALA','CONVERTIDO / PRODUTO','PRODUTO',1000,100],2);assert.equal(r.presence,'COMPARECEU');assert.equal(r.sold,true);assert.equal(r.vgv,1000)});

import {parseCsv,verifyHeader} from './csv.mjs';
test('CSV quoted values',()=>assert.deepEqual(parseCsv('A,B\r\n"12,50","a\n""b"""\r\n'),[['A','B'],['12,50','a\n"b"']]));
test('CSV validates source schema',()=>{let h=Array(38).fill('');Object.assign(h,{0:'DATA DO ATENDIMENTO',25:'HORÁRIO APRESENTAÇÃO',27:'BRINDE OFERTADO',28:'STATUS DE PRESENÇA',30:'STATUS DE VENDAS',37:'DATA DA APRESENTAÇÃO'});assert.deepEqual(verifyHeader([h,['test']]),[['test']]);assert.throws(()=>verifyHeader([['wrong']]))});
test('currency text with decimal point',()=>assert.equal(money('605.25'),605.25));

import {publicRecord} from './public-record.mjs';
test('public projection removes row reference and suppresses unknown free text',()=>{const x=publicRecord({row:15,consultant:'NOME CLIENTE',origin:'OBSERVAÇÃO LIVRE',sold:true,result:'CONVERTIDO / NOME',hotel:'LAGOA JARDINS'});assert.equal(x.row,undefined);assert.equal(x.consultant,'OUTROS / REVISAR');assert.equal(x.origin,'OUTROS / REVISAR');assert.equal(x.result,'CONVERTIDO');assert.equal(x.hotel,'LAGOA JARDINS')});

import {daily,range,monthBounds,totals} from './public/daily-model.js';
test('daily separates production, presentation and actual sale date',()=>{let r={ag:'2026-12-01',ap:'2026-12-04',saleDate:'2026-12-05',sold:true,presence:'COMPARECEU',vgv:1000,paid:50,offer:1,units:2,confirmation:'OK'};assert.equal(daily([r],'2026-12-01','2026-12-11').prod,1);assert.equal(daily([r],'2026-12-04','2026-12-11').present,1);assert.equal(daily([r],'2026-12-04','2026-12-11').sales,0);assert.equal(daily([r],'2026-12-05','2026-12-11').vgv,1000);assert.equal(daily([r],'2026-12-04','2026-12-03').future,1);});
test('daily range includes dates with no movement and month boundary',()=>{assert.equal(range('2026-12-01','2026-12-31').length,31);assert.deepEqual(monthBounds('2024-02-05'),['2024-02-01','2024-02-29']);assert.equal(totals(range('2026-12-01','2026-12-02').map(d=>daily([],d,'2026-12-11'))).agenda,0);});

import {monthActual,assess,cleanGoals,measures} from './public/goals-model.js';
test('monthly goals use actual sale date and elapsed days',()=>{const rows=[{ag:'2026-11-30',ap:'2026-12-01',saleDate:'2026-12-02',sold:true,presence:'COMPARECEU',vgv:1000,paid:100}];const c=monthActual(rows,'2026-12','2026-12-11');assert.equal(c.prod,0);assert.equal(c.sales,1);assert.equal(c.vgv,1000);assert.equal(c.elapsed,11);assert.equal(c.days,31);assert.equal(c.remaining,20);const a=assess(c.vgv,4000,measures.find(m=>m.key==='vgv'),c);assert.equal(a.missing,3000);assert.equal(a.pace,150);assert.equal(a.status,'Abaixo do ritmo')});
test('historical and future goal status, rate denominator and limit',()=>{const c=monthActual([],'2026-11','2026-12-11');assert.equal(c.presenceRate,null);assert.equal(assess(0,5,measures[0],c).status,'Não atingida');assert.equal(assess(null,50,measures[5],c).status,'Sem base');assert.equal(assess(10,15,measures[7],c).status,'Atingida');assert.equal(assess(0,5,measures[0],monthActual([],'2027-01','2026-12-11')).status,'Futuro')});
test('goal records are month and scope specific; invalid numbers removed',()=>{const g=cleanGoals({'2026-12':{team:{vgv:50000,presenceRate:105},'consultant:MILENA':{sales:4}}});assert.equal(g['2026-12'].team.vgv,50000);assert.equal(g['2026-12'].team.presenceRate,undefined);assert.equal(g['2026-12']['consultant:MILENA'].sales,4)});
