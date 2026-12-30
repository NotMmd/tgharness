// Run with Node >=22. Optional SDK path exercises real offline link generation.
const assert = require('node:assert/strict');
const {exchange} = require('../tgharness/core/money.cjs');
const sender = '0:' + '01'.repeat(32);
const req = {manifest:'https://example.org/tonconnect-manifest.json', sender,
  tx:{network:'-239',from:sender,messages:[{address:'fixture',amount:'1000000001'}]}};
const calls=[];
const wallet = {account:{address:sender,chain:'-239'}};
class Client {
  onStatusChange(fn){ this.status=fn; }
  connect(source){
    assert.equal(source.bridgeUrl, 'https://tonbridge.telegram.org');
    queueMicrotask(()=>this.status(wallet));
    return source.universalLink + '?startapp=fixture';
  }
  async sendTransaction(tx) {calls.push(tx);return {boc:'PRIVATE_BOC'};}
  async disconnect(){}
}
(async()=>{
  const events=[];
  const emit=x=>events.push(x);
  await exchange(Client,req,emit);
  assert.equal(calls.length,1);
  assert.equal(calls[0].from,sender);
  assert.equal(calls[0].messages[0].amount,'1000000001');
  assert.ok(calls[0].validUntil > Date.now()/1000);
  assert.ok(!JSON.stringify(events).includes('PRIVATE_BOC'));
  await exchange(Client,{...req,tx:null},emit);
  wallet.account.chain='-3';
  await assert.rejects(exchange(Client,req,emit));
  wallet.account.chain='-239';wallet.account.address='0:'+'ff'.repeat(32);
  await assert.rejects(exchange(Client,req,emit));
  assert.equal(calls.length,1);
  if(process.argv[2]) {
    const {TonConnect}=require(process.argv[2]);
    let linked=false;
    await assert.rejects(exchange(TonConnect,req,link=>{
      linked=link.startsWith('https://t.me/sendgrams?') && link.length>100;
      throw Error('offline stop');
    }));
    assert.ok(linked);
  }
  console.log('TON Connect offline checks OK');process.exit(0);
})().catch(e=>{ console.error(e.name, e.message.slice(0,80)); process.exit(1); });
