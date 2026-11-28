// Trusted compiler entry point. Project code is only bundled, not executed.
import path from 'node:path';
import { createHash } from 'node:crypto';
import { pathToFileURL } from 'node:url';
const [snapshot, toolchain] = process.argv.slice(2);
const {build} = await import(pathToFileURL(path.join(toolchain,'vite/dist/node/index.js')));
const {default:react} = await import(pathToFileURL(path.join(toolchain,'@vitejs/plugin-react/dist/index.js')));
const roots = [path.resolve(snapshot),path.resolve(toolchain)];
const confined = {name:'sealed-build-inputs',enforce:'pre',
  load(id) {
    const clean=id.split('?')[0];
    if (!path.isAbsolute(clean)) return;
    if (!roots.some(root=>clean===root || clean.startsWith(root.replaceAll('\\','/')+'/') || clean.startsWith(root+path.sep)))
      throw new Error('Unexpected module origin');
  }
};
const result = await build({
  root:snapshot, configFile:false, envDir:false, publicDir:false,
  logLevel:'silent', base:'/', css:{postcss:{plugins:[]}},
  plugins:[confined,react()],
  resolve:{alias:[
    {find:'react',replacement:path.join(toolchain,'react')},
    {find:'react-dom',replacement:path.join(toolchain,'react-dom')},
    {find:'react-router-dom',replacement:path.join(toolchain,'react-router-dom')},
    {find:'lucide-react',replacement:path.join(toolchain,'lucide-react')},
  ]},
  build:{write:false,modulePreload:false,cssCodeSplit:false,sourcemap:false,
    rollupOptions:{output:{assetFileNames:item=>item.names.some(n=>n.endsWith('.css'))?'site.css':'assets/[name]-[hash][extname]',
      inlineDynamicImports:true}}},
});
const items=(Array.isArray(result)?result:[result]).flatMap(r=>r.output);
const members=items.map(item=>{
  const bytes=Buffer.from(item.type==='asset'?item.source:item.code);
  return {name:item.fileName,type:item.type,digest:createHash('sha256').update(bytes).digest('hex'),blob:bytes.toString('base64')};
});
if (members.length>3 || members.some(item=>item.blob.length>1_200_000)) throw new Error('Unsupported review bundle');
process.stdout.write(JSON.stringify(members));
