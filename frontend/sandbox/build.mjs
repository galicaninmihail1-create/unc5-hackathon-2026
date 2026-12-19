import {rolldown} from 'rolldown';import fs from 'node:fs/promises';import {fileURLToPath} from 'node:url';import path from 'node:path';
const base=fileURLToPath(new URL('../',import.meta.url));const bundle=await rolldown({input:path.join(base,'sandbox/entry.js'),platform:'browser',treeshake:true});
const {output}=await bundle.generate({format:'iife',minify:true});await bundle.close();
if(output.length!==1||output[0].type!=='chunk')throw Error('Offline sandbox must be one chunk');
const txt=await fs.readFile(path.join(base,'sandbox/template.html'),'utf8'),js=output[0].code.replace(/<\/script/gi,'<\\/script');
await fs.writeFile(path.join(base,'../HAKAI_R11_Routes.html'),txt.replace('<!--RUNTIME-->',()=>'<script>'+js+'</script>'));
