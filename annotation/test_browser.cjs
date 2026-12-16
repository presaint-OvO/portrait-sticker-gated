// Optional integration test. Uses two completed sheets, a temporary CSV and a fresh browser profile.
const { chromium } = require("playwright-core");
const assert = require("node:assert/strict");
const { spawn, execFileSync } = require("node:child_process");
const { once } = require("node:events");
const fs = require("node:fs");
const os = require("node:os");
const path = require("node:path");
const { pathToFileURL } = require("node:url");
const { createInterface } = require("node:readline");

async function check(browser, url, ledger) {
  const page = await browser.newPage({viewport:{width:1366,height:840}});
  const errors = [];
  page.on("pageerror", e => errors.push(e));
  page.setDefaultTimeout(5000);
  const click = s => page.locator(s).click();
  const key = s => page.keyboard.press(s);
  const text = s => page.locator(s).textContent();
  const ready = () => page.waitForSelector("[data-verdict=pass]:enabled");
  const events = n => page.waitForFunction(n =>
    document.querySelector("#event-count").textContent === n+" 条", n);
  async function download(scope) {
    await click("#exports");
    const [file] = await Promise.all([page.waitForEvent("download"), click("#export-"+scope)]);
    return fs.readFileSync(await file.path(), "utf8");
  }
  async function upload(scope, csv) {
    await click("#imports");
    const [chooser] = await Promise.all([page.waitForEvent("filechooser"), click("#import-"+scope)]);
    await chooser.setFiles({name:"test.csv",mimeType:"text/csv",buffer:Buffer.from(csv)});
  }
  await page.goto(url);
  await ready();
  if (!ledger) {
    // A browser cannot automatically consent to the system file chooser.
    await page.evaluate(()=>{
      window.testCSV="existing work";
      window.showSaveFilePicker=async()=>({
        name:"test.csv",getFile:async()=>new File([window.testCSV],"test.csv"),
        createWritable:async()=>({write:async s=>{window.testCSV=s;},close:async()=>{}})
      });
    });
    await click("#exports"); await click("#sync-file"); await ready();
    assert.equal(await page.evaluate(()=>window.testCSV),"existing work");
    assert.match(await text("#warning"),/不会被覆盖/);
    await page.evaluate(()=>{window.testCSV="";});
    await click("#exports"); await click("#sync-file"); await ready();
    assert.match(await text("#storage"),/CSV/);
  }
  assert.equal(await text("#done"), "0 / 30");
  await page.locator("#task").selectOption("1");
  assert.equal(await text("#done"), "0 / 15");
  await key("1"); await events(1);
  assert.equal(await text("#emotion"),"哭泣");
  await key("2"); await events(2);
  await key("3");
  await click("#submit");
  assert.match(await text("#error"), /至少/);
  await key("Escape"); await events(2);
  assert.equal(await text("#emotion"),"生气");
  await click("[data-verdict=failed]");
  const tags = page.locator("#tags input");
  await tags.nth(0).check();
  await tags.nth(3).check();
  const note = '=过大, "位置不对"\n请换到右上方 123';
  await page.fill("#comment",note);
  await key("Control+Enter"); await events(3);
  assert.equal(await text("#emotion"),"喜爱");
  if (!ledger) assert.equal(await page.evaluate(()=>window.testCSV),await download("history"));
  await page.reload(); await ready(); await events(3);
  await click("#back"); await click("#reason");
  assert.equal(await page.inputValue("#comment"),note);
  assert.equal(await page.locator("#tags :checked").count(),2);
  await click(".dialogFoot [data-close]");
  const first = await download("task");
  assert.match(first,/怒气符号不对\|五官或肢体异常/);
  assert.ok(first.includes("'=过大, \"\"位置不对\"\""));
  await key("1"); await events(4);
  assert.ok(!(await download("all")).includes("位置不对"));
  const history = await download("history");
  assert.ok(history.includes("位置不对"));
  if (ledger) assert.equal(fs.readFileSync(ledger,"utf8"),history);
  await upload("task",first); await events(7);
  await click("[data-emotion=angry]");
  assert.match(await text("#reason"), /位置不对/);
  const csv = await download("all");
  const hashes = Array.from(new Set(csv.match(/[a-f0-9]{64}/g)));
  assert.equal(hashes.length,2);
  const old = "id,emotion,label,verdict,sheet_sha256\r\n"+
    "p0001,upset,烦躁,failed,"+hashes[0]+"\r\n"+
    "p0101,shy,害羞,pass,"+hashes[1]+"\r\n"+
    "p0001,proud,得意,pass,"+hashes[1]+"\r\n";
  await upload("task",old); await events(8);
  assert.match(await text("#notice"),/1 项无效或范围外、1 项版本不符/);
  assert.equal(await text("#done"),"3 / 15");
  await click("#missing"); assert.equal(await text("#emotion"),"烦躁");
  await key("3"); await page.fill("#comment","眼皮应压平");
  await click("#submit"); await events(9);
  assert.ok(await page.locator("#missing").isHidden());
  await upload("all",old); await events(10);
  await page.locator("#task").selectOption("0");
  assert.equal(await text("#done"),"5 / 30");
  for (let n=11; n<=21; n++) { await key("1"); await events(n); }
  await ready();
  assert.equal(await page.inputValue("#sample"),"p0101");
  await key("3"); await tags.nth(1).check();
  await click("#submit"); await events(22);
  assert.equal(await text("#done"),"17 / 30");
  await page.setViewportSize({width:360,height:760});
  await click("#back"); await click("[data-verdict=failed]");
  assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth &&
    document.querySelector("#failure").scrollWidth<=document.querySelector("#failure").clientWidth));
  await key("Escape");
  await page.reload(); await ready(); await events(22);
  if (ledger) assert.equal(fs.readFileSync(ledger,"utf8"),await download("history"));
  assert.deepEqual(errors,[]);
  await page.close();
  console.log(ledger ? "Local CSV OK" : "Offline OK");
}

(async()=>{
  const root=path.resolve(process.argv[2]||path.join(__dirname,"../../已验收表情包"));
  const temp=fs.mkdtempSync(path.join(os.tmpdir(),"sticker-annotation-"));
  const log=path.join(temp,"test.csv"), html=path.join(temp,"test.html");
  const args=[path.join(__dirname,"serve.py"),"--images",temp];
  const opts={windowsHide:true,env:{...process.env,PYTHONUTF8:"1"}};
  const python=process.env.PYTHON||"python";
  let child,browser;
  try {
    const pngs=fs.readdirSync(root).filter(n=>/^p\d+_4x4\.png$/.test(n));
    assert.ok(pngs.length>=2,"需要两张不同的成品图");
    for(const [i,pid] of ["p0001","p0101"].entries())
      fs.copyFileSync(path.join(root,pngs[i]),path.join(temp,pid+"_4x4.png"));
    execFileSync(python,[...args,"--build",html],opts);
    child=spawn(python,[...args,"--port","0","--log",log],opts);
    const out=createInterface({input:child.stdout});
    const [line]=await Promise.race([once(out,"line"),once(child,"exit").then(()=>{throw Error("服务启动失败")})]);
    browser=await chromium.launch({channel:process.env.BROWSER_CHANNEL||"msedge"});
    await check(browser,line.split(" ")[0],log);
    await check(browser,pathToFileURL(html).href);
  } finally {
    if(browser) await browser.close();
    if(child && child.exitCode===null) {
      const done=once(child,"exit"); child.kill(); await done;
    }
    for(const name of ["p0001_4x4.png","p0101_4x4.png","test.csv","test.html"])
      fs.rmSync(path.join(temp,name),{force:true});
    fs.rmdirSync(temp);
  }
})().catch(e=>{console.error(e);process.exitCode=1;});
