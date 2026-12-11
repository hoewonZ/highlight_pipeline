const fs=require('node:fs');
const path=require('node:path');
const assert=require('node:assert/strict');
const html=fs.readFileSync(path.join(__dirname,'..','timeline.html'),'utf8');
const start=html.indexOf('async function writeLocalSceneEdits(');
const end=html.indexOf('async function loadFromBase(',start);
assert(start>=0&&end>start);
const original=JSON.stringify({scenes:[{idx:1,start:0,end:5,category:'gameplay'}]});
const changed=JSON.stringify({scenes:[{idx:1,start:0,end:5,category:'cutscene'}]});
const files=new Map([['scenes.json',original]]);
let picks=0,failBackup=false;
const folder={name:'result',
  async getFileHandle(name,options={}){
    if(!files.has(name)){
      if(!options.create){const error=new Error('missing');error.name='NotFoundError';throw error;}
      files.set(name,'');
    }
    return {async getFile(){return {text:async()=>files.get(name)};},
      async createWritable(){let value;return {
        async write(text){if(failBackup&&name==='scenes.json.bak')throw new Error('backup failed');value=text;},
        async close(){files.set(name,value);},async abort(){}};}};
  },async removeEntry(name){files.delete(name);}};
const api=new Function('window',html.slice(start,end)+';return writeLocalSceneEdits;')({
  async showDirectoryPicker(){picks++;return folder;}});
(async()=>{
  const first=await api(changed,original,null);
  assert(first.backup_created);
  assert.equal(files.get('scenes.json.bak'),original);
  assert.equal(files.get('scenes.json'),changed);
  const second=await api(original,changed,first.folder);
  assert(!second.backup_created);
  assert.equal(picks,1);
  assert.equal(files.get('scenes.json.bak'),original);
  await assert.rejects(api(changed,changed,folder),/加载版本不一致/);
  assert.equal(files.get('scenes.json'),original);
  files.delete('scenes.json.bak');failBackup=true;
  await assert.rejects(api(changed,original,folder),/backup failed/);
  assert.equal(files.get('scenes.json'),original);
  assert(!files.has('scenes.json.bak'));
  console.log('PASS: local directory writeback, first backup, repeated saves, conflict rejection and failed-backup cleanup');
})().catch(error=>{console.error(error);process.exitCode=1;});
