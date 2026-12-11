import test from 'node:test';import assert from 'node:assert/strict';import {date,money,gift,normalize} from './normalize.mjs';
test('dates',()=>{assert.equal(date(46367),'2026-12-11');assert.equal(date('11/12/2026 - 09:00'),'2026-12-11');assert.equal(date('31/02/2026'),'')});
test('currency',()=>assert.equal(money('R$ 58.990,00'),58990));
test('gift',()=>{assert.equal(gift('DIÁRIAS DE RETORNO').units,null);assert.equal(gift('2 JANTARES + 1 CHD').units,3)});
test('status',()=>{let r=normalize([46367,'','OPERADOR','','SIM','SR TITULO'],[],['HOTEL','11/12/2026 - 09:00','OK','SEM BRINDE','COMPARECERAM','SALA','CONVERTIDO / PRODUTO','PRODUTO',1000,100],2);assert.equal(r.presence,'COMPARECEU');assert.equal(r.sold,true);assert.equal(r.vgv,1000)});
