// Real packaged-window smoke. Uses only a disposable home and never calls a model.
// node tests/packaged-smoke.cjs <app executable> <venv> <playwright-core directory> <evidence directory>
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const crypto = require('node:crypto');
const { spawnSync } = require('node:child_process');
const [binary, venv, driver, evidence] = process.argv.slice(2);
if (!evidence) throw new Error('expected app executable, venv, playwright-core and evidence directory');
const { _electron } = require(driver);
const home = fs.mkdtempSync(path.join(os.tmpdir(), 'moss-package-smoke-'));
const reqs = path.resolve(__dirname, '../services/chassis/requirements.txt');
fs.mkdirSync(evidence, {recursive: true});
fs.cpSync(venv, path.join(home, 'venv'), {recursive: true});
fs.writeFileSync(path.join(home, 'venv/.reqs-hash'), crypto.createHash('sha256').update(fs.readFileSync(reqs)).digest('hex').slice(0, 16));
fs.mkdirSync(path.join(home, 'data'));
fs.mkdirSync(path.join(home, 'workspace'));
const code = `import sys; sys.path.insert(0, ${JSON.stringify(path.resolve(__dirname, '../services/chassis'))}); import store; store.init_db(); s=store.create_session('保留数据验收'); store.add_message(s['id'],'user','历史消息不应被清理'); store.upsert_memory('测试偏好应保留')`;
const env = {...process.env, MOSS_HOME:home, MOSS_DATA:path.join(home,'data'), HERMES_HOME:path.join(home,'empty-hermes'), MOSS_CODEX_WORKSPACE:path.join(home,'workspace'), PYTHONDONTWRITEBYTECODE:'1'};
delete env.ELECTRON_RUN_AS_NODE;
delete env.MOSS_TOKEN;
const seed = spawnSync(path.join(home,'venv/bin/python'), ['-B','-c', code], {env, encoding:'utf8'});
if(seed.status !== 0) throw new Error(seed.stderr);
let electron;
let apiBase;
const report = {home, version:'0.1.1', errors:[]};
(async()=>{
  try {
    electron = await _electron.launch({executablePath:binary, env, timeout:60000});
    const page = await electron.firstWindow();
    page.on('pageerror', e => report.errors.push(e.message));
    await page.waitForURL('moss://app/**', {timeout:30000});
    await page.getByText('底盘在线', {exact:true}).waitFor({timeout:60000});
    const safeConfig = await page.evaluate(async()=>{
      const config = await window.moss.getConfig();
      const health = await fetch(config.apiBase+'/health', {headers:{Authorization:'Bearer '+config.token}}).then(r=>r.json());
      return {apiBase:config.apiBase, instanceId:config.instanceId, appVersion:config.appVersion, product:health.product, healthInstanceId:health.instanceId, tokenIsDefault:config.token==='moss-desktop-dev'};
    });
    apiBase=safeConfig.apiBase;
    assert.equal(safeConfig.product,'moss');
    assert.equal(safeConfig.appVersion,'0.1.1');
    assert.equal(safeConfig.instanceId,safeConfig.healthInstanceId);
    assert.equal(safeConfig.tokenIsDefault,false);
    assert.notEqual(new URL(apiBase).port,'8791');
    await page.locator('.session-item').filter({hasText:'保留数据验收'}).click();
    await page.getByText('历史消息不应被清理',{exact:true}).waitFor();
    await page.getByRole('button',{name:'新对话',exact:true}).click();
    await page.getByRole('heading',{name:'有什么可以帮你？'}).waitFor();
    await page.locator('.session-item').filter({hasText:'保留数据验收'}).click();
    await page.getByText('历史消息不应被清理',{exact:true}).waitFor();
    await page.screenshot({path:path.join(evidence,'moss-0.1.1-packaged.png')});
    Object.assign(report,{...safeConfig, uiUrl:page.url(),historyPreserved:true,defaultModel:await page.locator('select').inputValue(),screenshot:'moss-0.1.1-packaged.png'});
    assert.equal(report.defaultModel,'default');
    assert.deepEqual(report.errors,[]);
    await electron.close();
    electron=null;
    let offline=false;
    try { await fetch(apiBase+'/health',{signal:AbortSignal.timeout(2000)}); } catch {offline=true;}
    assert.equal(offline,true,'owned backend must stop on app quit');
    report.backendStoppedOnQuit=offline;
    report.ok=true;
  } catch(error) {
    report.ok=false; report.failure=error.stack;
    if(electron){
      try{await electron.firstWindow().then(p=>p.screenshot({path:path.join(evidence,'moss-packaged-failure.png')}));}catch{}
    }
    throw error;
  } finally {
    if(electron) await electron.close().catch(()=>{});
    fs.writeFileSync(path.join(evidence,'packaged-smoke.json'),JSON.stringify(report,null,2));
    console.log(JSON.stringify(report,null,2));
  }
})().catch(()=>{process.exitCode=1;});
