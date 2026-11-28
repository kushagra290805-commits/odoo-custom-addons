// Server-installed test template; the only input is two plain-text headings.
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { createHash } from 'node:crypto';
import { build } from 'file:///D:/ODOO/nexora-console/node_modules/vite/dist/node/index.js';

const copy = JSON.parse(readFileSync(0,'utf8'));
if (Object.keys(copy).sort().join(',') !== 'details,home' ||
    Object.values(copy).some(text => typeof text !== 'string' || text.length < 1 || text.length > 120)) {
  throw new Error('Unsupported test copy');
}
const escape = value => value.replace(/[&<>"']/g,ch=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[ch]));
const root = fileURLToPath(new URL('./review_fixture/',import.meta.url));
const output = await build({
  root, envDir:false, configFile:false, publicDir:false, base:'./', logLevel:'silent',
  plugins:[{
    name:'approved-review-fixture',
    transformIndexHtml(html) { return html.replace('__REVIEW_DETAILS__',()=>escape(copy.details)); },
    resolveId(id) { if (id === 'virtual:review-copy') return '\0virtual:review-copy'; },
    load(id) { if (id === '\0virtual:review-copy') return 'export default '+JSON.stringify(copy); },
  }],
  resolve:{alias:[
    {find:'react-dom/client',replacement:'D:/ODOO/nexora-console/node_modules/react-dom/client.js'},
    {find:'react',replacement:'D:/ODOO/nexora-console/node_modules/react/index.js'},
  ]},
  build:{write:false,modulePreload:false,cssCodeSplit:false,rollupOptions:{
    input:{home:path.join(root,'index.html'),details:path.join(root,'details/index.html')},
    output:{assetFileNames:item=>item.names.includes('style.css')?'site.css':'assets/[name]-[hash][extname]'},
  }},
});
const members=(Array.isArray(output)?output:[output]).flatMap(result=>result.output).map(item=>{
  const source=Buffer.from(item.type==='asset'?item.source:item.code);
  return {name:item.fileName,type:item.type,digest:createHash('sha256').update(source).digest('hex'),blob:source.toString('base64')};
});
process.stdout.write(JSON.stringify(members));
