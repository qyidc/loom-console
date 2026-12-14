const fs = require('fs');
const s = fs.readFileSync('C:/ai/loom-gui/web/app.js', 'utf8');
try { new Function(s); console.log('js syntax ok', s.length); }
catch (e) { console.log('JS ERROR:', e.message); const m = /<anonymous>:(\d+)/.exec(e.stack||''); console.log((e.stack||'').split('\n').slice(0,4).join('\n')); }
