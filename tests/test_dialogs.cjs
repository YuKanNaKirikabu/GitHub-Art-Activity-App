const { spawn } = require("node:child_process");
const assert = require("node:assert/strict");
const http = require("node:http");
const fs = require("node:fs");
const path = require("node:path");
const os = require("node:os");
const test = require("node:test");
const { setTimeout: sleep } = require("node:timers/promises");

const browser = process.env.BROWSER_PATH || [
  "C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
  "C:/Program Files/Google/Chrome/Application/chrome.exe",
].find(p => fs.existsSync(p));

test("replacement and preset deletion require the in-app confirmation", {skip: !browser, timeout: 50000}, async () => {
  const profile = fs.mkdtempSync(path.join(os.tmpdir(), "art-dialog-test-"));
  const writes = [];
  const target = "example/private-art";
  const server = http.createServer(async (req, res) => {
    const file = {"/": "index.html", "/app.js": "app.js", "/style.css": "style.css"}[req.url];
    if (file) {
      res.setHeader("Content-Type", {"index.html":"text/html; charset=utf-8", "app.js":"text/javascript", "style.css":"text/css"}[file]);
      return res.end(fs.readFileSync(path.join(__dirname, "..", "static", file)));
    }
    res.setHeader("Content-Type", "application/json");
    if (req.url === "/api/status") return res.end(JSON.stringify({git:true, tokenConfigured:true, authenticated:true, account:"example", target}));
    if (req.url === "/api/presets") return res.end(JSON.stringify({presets:{"demo <b>":{}}}));
    if (req.method === "POST") {
      let body = "";
      for await (const chunk of req) body += chunk;
      writes.push([req.url, JSON.parse(body)]);
      return res.end(JSON.stringify({message: "Stub OK", repo: target}));
    }
    res.writeHead(404).end("{}");
  });
  await new Promise(resolve => server.listen(0, "127.0.0.1", resolve));
  const child = spawn(browser, ["--headless", "--no-first-run", "--disable-background-networking", "--remote-debugging-port=0", "--user-data-dir=" + profile, "http://127.0.0.1:" + server.address().port], {windowsHide:true, stdio:"ignore"});
  const exited = new Promise(resolve => child.once("exit", resolve));
  let ws;
  const waitFor = async predicate => {
    for (let i=0; i<250; ++i) {
      const result = await predicate();
      if (result) return result;
      await sleep(50);
    }
    assert.fail("Timed out waiting for expected browser state");
  };
  try {
    const portFile = path.join(profile,"DevToolsActivePort");
    await waitFor(() => fs.existsSync(portFile));
    const port = fs.readFileSync(portFile, "utf8").split(/\r?\n/)[0];
    const pages = await (await fetch("http://127.0.0.1:" + port + "/json/list")).json();
    ws = new WebSocket(pages.find(p => p.type === "page").webSocketDebuggerUrl);
    await new Promise((resolve,reject) => {ws.addEventListener("open",resolve,{once:true}); ws.addEventListener("error",reject,{once:true});});
    const browserDialogs = [];
    let id = 0;
    const pending = new Map();
    ws.addEventListener("message", ({data}) => {
      const reply = JSON.parse(data);
      if (reply.method === "Page.javascriptDialogOpening") browserDialogs.push(reply.params);
      if (pending.has(reply.id)) {pending.get(reply.id)(reply); pending.delete(reply.id);}
    });
    const cdp = (method,params) => new Promise(resolve => {
      pending.set(++id, resolve);
      ws.send(JSON.stringify({id, method, params}));
    });
    const run = async expression => {
      const reply = await cdp("Runtime.evaluate",{expression, returnByValue:true});
      assert.ok(!reply.error && !reply.result.exceptionDetails, JSON.stringify(reply));
      return reply.result.result.value;
    };
    await cdp("Page.enable");
    await waitFor(() => run("document.querySelector('#publish')?.disabled === false && document.querySelector('#deletePreset')?.disabled === false"));
    await run("document.querySelector('.day:not(:disabled)').click(); document.querySelector('#publish').focus(); document.querySelector('#publish').click()");
    assert.equal(await run("document.querySelector('#actionDialog').open && document.activeElement.value"), "cancel");
    assert.match(await run("document.querySelector('#actionMessage').textContent"), /example\/private-art/);
    assert.match(await run("document.querySelector('#actionMessage').textContent"), /будет удалён/);
    await cdp("Input.dispatchKeyEvent", {type:"keyDown", key:"Escape", code:"Escape", windowsVirtualKeyCode:27});
    await cdp("Input.dispatchKeyEvent", {type:"keyUp", key:"Escape", code:"Escape", windowsVirtualKeyCode:27});
    await waitFor(() => run("!document.querySelector('#actionDialog').open && document.activeElement.id === 'publish' && !dialogPending"));
    assert.deepEqual(writes, []);
    await run("document.querySelector('#publish').click()");
    assert.equal(await run("document.querySelector('#actionDialog').open"), true);
    await run("document.querySelector('#actionConfirm').click()");
    await waitFor(() => writes.length === 1);
    assert.equal(writes[0][0], "/api/publish-reset");
    assert.equal(writes[0][1].confirmRepo, target);
    assert.equal(writes[0][1].confirmReset, true);
    assert.equal(writes[0][1].dates.length, 1);
    await run("document.querySelector('#deletePreset').click()");
    assert.match(await run("document.querySelector('#actionMessage').textContent"), /demo <b>/);
    assert.equal(await run("document.querySelector('#actionMessage b')"), null);
    await run("document.querySelector('#actionDialog [value=cancel]').click()");
    await waitFor(() => run("dialogPending === false"));
    assert.equal(await run("document.querySelector('#actionDialog').open"), false);
    assert.equal(writes.length, 1);
    await run("document.querySelector('#deletePreset').click()");
    assert.equal(await run("document.querySelector('#actionDialog').open"), true);
    await run("document.querySelector('#actionConfirm').click()");
    await waitFor(() => writes.length === 2);
    assert.deepEqual(writes[1], ["/api/presets/delete", {name:"demo <b>"}]);
    await run(`[...document.querySelectorAll('.day:not(:disabled)')].slice(0,144).forEach(el => chosen.add(el.dataset.date));
      document.querySelector('#count').value = '300'; document.querySelector('#count').dispatchEvent(new Event('input'));
      document.querySelector('#plan').click()`);
    assert.match(await run("document.querySelector('#result').textContent"), /40 000/);
    assert.equal(writes.length, 2);
    await run(`document.querySelector('#count').value = '110'; document.querySelector('#count').dispatchEvent(new Event('input'))`);
    assert.equal(await run("document.querySelector('#perDayStat').textContent"), "110");
    assert.equal((await run("document.querySelector('#totalStat').textContent")).replace(/\s/g, ""), "15840");
    assert.equal(await run("document.querySelector('#result').textContent"), "");
    assert.deepEqual(browserDialogs, []);
  } finally {
    ws?.close();
    child.kill();
    await Promise.race([exited,sleep(1000)]);
    server.close();
    try {fs.rmSync(profile,{recursive:true,force:true,maxRetries:3});} catch {}
  }
});
