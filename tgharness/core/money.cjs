// Single-use Telegram Money connection. No session files or signed BoCs on stdout.
'use strict';
const source = {universalLink: 'https://t.me/sendgrams', bridgeUrl: 'https://tonbridge.telegram.org'};

async function exchange(Client, {manifest, sender, tx}, display) {
  const memory = new Map();
  const storage = {
    getItem: async k => memory.get(k) ?? null,
    setItem: async (k, v) => { memory.set(k, v); },
    removeItem: async k => { memory.delete(k); }
  };
  const client = new Client({manifestUrl: manifest, storage, analytics: {mode:'off'}});
  const connected = new Promise((resolve, reject) => {
    client.onStatusChange(w => w ? resolve(w) : reject(Error('disconnected')), reject);
  });
  const link = client.connect(source);
  if (!/^https:\/\/t\.me\/sendgrams\?[^\s]+$/.test(link)) throw Error('link');
  display(link);
  const wallet = await connected;
  try {
    if (wallet.account.chain !== '-239' || wallet.account.address !== sender) throw Error('account');
    display('Connected: mainnet sender matches.');
    if (tx) {
      display('Check the sender, recipient, amount and fees in Telegram Money. Reject any mismatch.');
      const result = await client.sendTransaction({...tx, validUntil: Math.floor(Date.now()/1000)+120});
      if (!result?.boc) throw Error('no response');
      display('Wallet returned a signed transaction. Settlement not verified. Check activity before retrying.');
    }
  } finally {
    await client.disconnect();
  }
}
module.exports = {exchange};

if (require.main === module) {
  const fs = require('node:fs');
  const sdk = process.argv[2];
  if (JSON.parse(fs.readFileSync(sdk + '/package.json')).version !== '5.1.2') process.exit(2);
  const {TonConnect} = require(sdk);
  const write = process.stdout.write.bind(process.stdout);
  console.log = console.warn = console.error = console.debug = console.info = () => {};
  exchange(TonConnect, JSON.parse(fs.readFileSync(0, 'utf8')), line => write(line+'\n'))
    .then(() => process.exit(0), () => process.exit(1));
}
