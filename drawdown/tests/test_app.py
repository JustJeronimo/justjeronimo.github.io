"""drawdown end-to-end checks. Run from the repo root:  python3 drawdown/tests/test_app.py
Needs: python playwright + a Chrome/Chromium (set CHROME=/path if not /usr/bin/google-chrome)."""
import os, sys, json, threading, functools, http.server, socketserver, re, subprocess, tempfile
from playwright.sync_api import sync_playwright

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), '..', '..'))
CHROME = os.environ.get('CHROME', '/usr/bin/google-chrome')
PORT = 8799
fails = []
def check(name, ok, info=''):
    print(('PASS ' if ok else 'FAIL ') + name + (f'  ({info})' if info else ''))
    if not ok: fails.append(name)

# 0. script parses
html = open(os.path.join(ROOT, 'coffee', 'index.html')).read()
js = re.search(r'<script>([\s\S]*)</script>', html).group(1)
with tempfile.NamedTemporaryFile('w', suffix='.js', delete=False) as f: f.write(js)
check('script parses', subprocess.run(['node', '--check', f.name]).returncode == 0)

def tesseract_json(png, psm='3'):
    """Stand-in for Tesseract.js in tests: the same engine (tesseract CLI), same result shape."""
    import csv, io
    with tempfile.TemporaryDirectory() as d:
        open(os.path.join(d, 'in.png'), 'wb').write(png)
        subprocess.run(['tesseract', os.path.join(d, 'in.png'), os.path.join(d, 'out'), '--psm', psm, 'txt', 'tsv'], capture_output=True)
        text = open(os.path.join(d, 'out.txt')).read(); rows = list(csv.DictReader(io.StringIO(open(os.path.join(d, 'out.tsv')).read()), delimiter='\t', quoting=3))
    words, lines = [], {}
    for r in rows:
        if r['level'] != '5' or not (r.get('text') or '').strip(): continue
        x, y, w, h, c = (int(r['left']), int(r['top']), int(r['width']), int(r['height']), float(r['conf']))
        words.append({'text': r['text'], 'confidence': c, 'bbox': {'x0': x, 'y0': y, 'x1': x + w, 'y1': y + h}})
        k = (r['block_num'], r['par_num'], r['line_num']); L = lines.setdefault(k, {'w': [], 'x0': x, 'y0': y, 'x1': x + w, 'y1': y + h})
        L['w'].append((r['text'], c)); L['x0'] = min(L['x0'], x); L['y0'] = min(L['y0'], y); L['x1'] = max(L['x1'], x + w); L['y1'] = max(L['y1'], y + h)
    ls = [{'text': ' '.join(t for t, _ in L['w']), 'confidence': sum(c for _, c in L['w']) / len(L['w']), 'bbox': {k: L[k] for k in ('x0', 'y0', 'x1', 'y1')}} for L in lines.values()]
    return {'text': text, 'words': words, 'lines': ls}

class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_POST(self):
        import base64
        body = self.rfile.read(int(self.headers['Content-Length'])).decode()
        out = json.dumps(tesseract_json(base64.b64decode(body.split(',', 1)[1]), self.headers.get('X-Psm', '3'))).encode()
        self.send_response(200); self.send_header('Content-Type', 'application/json'); self.end_headers(); self.wfile.write(out)
Handler = functools.partial(Quiet, directory=ROOT)
socketserver.TCPServer.allow_reuse_address = True
httpd = socketserver.TCPServer(('127.0.0.1', PORT), Handler)
threading.Thread(target=httpd.serve_forever, daemon=True).start()
URL = f'http://127.0.0.1:{PORT}/coffee/'

SEED = {
 "setup_a": {"id": "setup_a", "kind": "setup", "created": 1, "name": "V60 at home", "brewer": "Hario V60", "grinderId": "fellow-ode-2", "grinder": "Fellow Ode Gen 2", "kettle": "Fellow Stagg EKG"},
 "bean_a": {"id": "bean_a", "kind": "bean", "created": 2, "name": "Kochere", "roaster": "Example Roasters", "origin": "Ethiopia", "process": "Washed"},
 "brew_a": {"id": "brew_a", "kind": "brew", "date": "2026-11-17T07:30:00Z", "setupId": "setup_a", "beanId": "bean_a", "dose": 15, "water": 250, "grind": "4.1", "temp": 94, "bloomWater": 45, "bloomTime": 45, "time": 172, "rating": 3, "tags": ["sour", "thin"], "notes": "Bright"},
 "prefs": {"id": "prefs", "kind": "prefs", "setupId": "setup_a", "plan": None}}

MOCK_AI = """
window.__calls=[];
window.claude={use:(n)=>Promise.resolve(n==='sample'?(()=>{
  const f=async()=>{throw {code:'x'}};
  f.json=(p,o)=>{const active=navigator.userActivation?navigator.userActivation.isActive:null; window.__calls.push({active,images:(o&&o.images||[]).length});
    if(!active) return Promise.reject({code:'needs_tap'});
    return Promise.resolve({bean:{name:'Kochere',roaster:'Test',origin:'Ethiopia',process:'Washed',roastLevel:'light',roastDate:''},recipe:{dose:15,water:250,grind:'4.1',temp:94,bloomWater:45,bloomTime:45,targetTime:'3:00'}});};
  f.limits=async()=>({images:true}); return f;})():null)};
"""

def location_hash(pg): return pg.evaluate('location.hash')

with sync_playwright() as p:
    b = p.chromium.launch(executable_path=CHROME)
    def page(init=None):
        pg = b.new_page(viewport={"width": 390, "height": 844}, device_scale_factor=2, has_touch=True)
        errs = []; pg.on('pageerror', lambda e: errs.append(str(e)))
        if init: pg.add_init_script(init)
        pg.goto(URL); pg.evaluate(f"localStorage.setItem('brewlog-v1', JSON.stringify({json.dumps(SEED)}))"); pg.reload(); pg.wait_for_timeout(900)
        return pg, errs

    # 1. grinder table: every slider grinder round-trips its pour-over range
    pg, errs = page()
    bad = pg.evaluate("""() => GRINDERS.filter(g => g.kind !== 'text').filter(g => { const z = gZone(g); return !z || gStr(g, gIdx(g, g.po[0])) === '' || gIdx(g, g.po[1]) == null; }).map(g => g.id)""")
    check('grinder table parses', not bad, ','.join(bad))
    check('name matching', pg.evaluate("matchGrinder('Fellow Ode Brew Grinder Gen 2')?.id === 'fellow-ode-2' && matchGrinder('Baratza Encore ESP')?.id === 'baratza-encore-esp' && !matchGrinder('my weird grinder')"))

    # 1b. dial-in engine scenarios (Fellow Ode Gen 2 setup)
    D = pg.evaluate('''() => {
      const st = setupById('setup_a'), base = {id:'x', date:'2026-11-17T08:00:00Z', dose:15, water:250, grind:'4.1', temp:94, bloomWater:45, bloomTime:45, time:180};
      const adv = (b, hist=[]) => ruleAdvice({...base, ...b}, st, hist);
      return {
        sourFast: adv({tags:['sour','thin'], time:140}).next.grind,
        bitter: adv({tags:['bitter','astringent']}).next.grind,
        both: adv({tags:['sour','bitter']}),
        bracket: adv({grind:'5', tags:['sour']}, [{id:'p', date:'2026-11-16T08:00:00Z', grind:'3', tags:['bitter'], time:180}]).next.grind,
        good: adv({tags:['sweet','balanced'], rating:4}),
        tempLever: adv({grind:'3.1', tags:['sour']}, [{id:'p1', date:'2026-11-16T08:00:00Z', grind:'3.2', tags:['sour'], time:180},{id:'p2', date:'2026-11-15T08:00:00Z', grind:'4', tags:['sour'], time:180}]).next,
        lightEth: starterRecipe({roastLevel:'light', process:'Washed', origin:'Guji, Ethiopia', altitude:'2.100 m'}, st),
        darkNat: starterRecipe({roastLevel:'dark', process:'Natural', origin:'Brazil'}, st)
      };
    }''')
    check('dial-in: sour + fast → two steps finer', D['sourFast'] == '3.2', D['sourFast'])
    check('dial-in: bitter → coarser', D['bitter'] == '5', D['bitter'])
    check('dial-in: sour + bitter → coarser, uneven', D['both']['next']['grind'] == '4.2' and 'uneven' in D['both']['summary'], D['both']['summary'])
    check('dial-in: brackets between cups', D['bracket'] == '4', D['bracket'])
    check('dial-in: good cup is kept', D['good']['next']['grind'] == '4.1' and 'Lock it in' in D['good']['summary'])
    check('dial-in: temperature after two grind moves', D['tempLever']['grind'] == '3.1' and D['tempLever']['temp'] == 96, str(D['tempLever']))
    check('starter: light washed Ethiopian, high grown', D['lightEth']['temp'] == 97 and D['lightEth']['grind'] == '3.2' and D['lightEth']['water'] == 240, str(D['lightEth']))
    check('starter: dark natural', D['darkNat']['temp'] == 89 and D['darkNat']['grind'] == '5.1', str(D['darkNat']))
    check('grinder images exist', all(os.path.exists(os.path.join(ROOT, 'coffee', 'assets', 'grinders', i + '.png')) for i in pg.evaluate('GRINDERS.map(g => g.id)')))

    # 2. guided brew page: opens on the Brew step, hero timer, skip, stop → taste → log
    check('opens on brew step', 'Brew' in pg.inner_text('.fl-step.on .fl-sh'), pg.inner_text('.fl-step.on .fl-sh'))
    check('beans and gear folded in', pg.locator('.fl-step.done').count() == 3 and pg.locator('#tab1').count() == 1 and not pg.locator('nav').is_visible())
    pg.evaluate("window.__snd=[]; ['tick','tap','second','chime','start','stop','snap'].forEach(k => { const f = SFX[k]; SFX[k] = (...a) => { window.__snd.push(k); return f(...a); }; })")
    pg.click('[data-act=timerToggle]'); pg.evaluate('T.start = Date.now() - 62000'); pg.wait_for_timeout(500)
    pg.wait_for_timeout(200)
    check('audio unlocks on tap', pg.evaluate('SFX.state') == 'running' and pg.evaluate('SFX.ready') >= 14, pg.evaluate('SFX.state'))
    snd = pg.evaluate('window.__snd')
    check('timer sounds: start + pour chime', 'start' in snd and 'chime' in snd, str(snd))
    check('timer shows pour 1', 'POUR 1' in pg.inner_text('#h-l').upper() and 'Pour to' in pg.inner_text('#h-s'), pg.inner_text('#h-l'))
    check('rolling counter digits', pg.locator('#h-t .rc').count() == 3 and pg.get_attribute('#h-t', 'aria-label') in ('1:02', '1:03'), str(pg.get_attribute('#h-t', 'aria-label')))
    check('step text animates on change', 'swap' in pg.eval_on_selector('#h-s', 'e => e.className'))
    pg.click('[data-act=timerSkip]'); pg.wait_for_timeout(300)
    check('skip jumps to pour 2', 'POUR 2' in pg.inner_text('#h-l').upper(), pg.inner_text('#h-l'))
    pg.screenshot(path='/tmp/drawdown-brew.png')
    pg.click('[data-act=timerStop]'); pg.wait_for_timeout(500)
    check('stop opens taste', 'Taste' in pg.inner_text('.fl-step.on .fl-sh'))
    pg.click('[data-act=tRate][data-id="4"]'); pg.click('[data-act=tTag][data-id=sweet]'); pg.fill('#t-notes', 'Stone fruit')
    pg.click('[data-act=tLog]'); pg.wait_for_timeout(700)
    nb = pg.evaluate('S.brews[0]')
    check('brew logged', pg.evaluate('S.brews.length') == 2 and nb['rating'] == 4 and nb['tags'] == ['sweet'] and nb['notes'] == 'Stone fruit' and nb['time'] >= 75, str(nb))
    pg.evaluate('closeSheet()'); pg.wait_for_timeout(500)
    pg.click('.fl-step [data-act=step][data-id="0"]'); pg.wait_for_timeout(500)
    check('beans step opens', pg.locator('.fl-stack[data-bean]').count() == 1)
    pg.screenshot(path='/tmp/drawdown-beans.png')
    pg.click('.fl-stack[data-bean] .fl-nm'); pg.wait_for_timeout(450); pg.click('.fl-stack[data-bean] [data-act=keepBean]'); pg.wait_for_timeout(500)
    check('picking beans moves to recipe', 'Recipe' in pg.inner_text('.fl-step.on .fl-sh'))

    # 2b. DialKit-style sliders in Adjust: drag, tap-snap, type a value, grind steps
    pg.evaluate("goStep(2)"); pg.wait_for_timeout(400)
    pg.click('[data-act=editPlan]'); pg.wait_for_timeout(700)
    bx = pg.locator('.dk[data-for=p-water]').bounding_box(); y = bx['y'] + bx['height'] / 2
    pg.mouse.move(bx['x'] + 20, y); pg.mouse.down(); pg.mouse.move(bx['x'] + bx['width'] * .5, y, steps=6); pg.mouse.move(bx['x'] + bx['width'] * .4, y, steps=4); pg.mouse.up(); pg.wait_for_timeout(300)
    w = pg.evaluate("+document.getElementById('p-water').value")
    check('slider drag sets water', 300 <= w <= 340 and w % 5 == 0, str(w))
    pg.mouse.click(bx['x'] + bx['width'] * .2 + 2, y); pg.wait_for_timeout(600)
    check('slider tap snaps to a tenth', pg.evaluate("+document.getElementById('p-water').value") == 210, pg.evaluate("document.getElementById('p-water').value"))
    vb = pg.locator('#p-dose-o').bounding_box(); pg.mouse.click(vb['x'] + vb['width'] / 2, vb['y'] + vb['height'] / 2); pg.wait_for_timeout(300)
    pg.keyboard.press('Control+a'); pg.keyboard.type('16.5'); pg.keyboard.press('Enter'); pg.wait_for_timeout(300)
    check('slider typed value', pg.evaluate("+document.getElementById('p-dose').value") == 16.5)
    gb = pg.locator('.dk[data-for=g-range]').bounding_box()
    pg.locator('.dk[data-for=g-range]').focus(); pg.keyboard.press('ArrowRight'); pg.wait_for_timeout(200)
    check('grind slider steps the Ode dial', pg.evaluate("readGrind()") == '4.2', pg.evaluate("readGrind()"))
    pg.screenshot(path='/tmp/drawdown-sliders.png')
    pg.click('#sheet-save'); pg.wait_for_timeout(500)
    check('adjust saves', pg.evaluate("curPlan().water") == 230 and pg.evaluate("curPlan().dose") == 16.5 and pg.evaluate("curPlan().grind") == '4.2', str(pg.evaluate("curPlan()")))
    # 2c. portions: coffee drives water, bloom, time and grind; your own tweaks become the new base
    pg.evaluate("save({ ...S.prefs, plan:{ dose:15, water:250, grind:'4.1', temp:94, bloomWater:45, bloomTime:45, targetTime:'3:00', source:'x' } })"); pg.wait_for_timeout(200)
    pg.click('[data-act=editPlan]'); pg.wait_for_timeout(700)
    setv = "([id, v]) => { const r = document.getElementById(id); r.value = v; r.dispatchEvent(new Event('input', { bubbles:true })); }"
    val = lambda i: pg.evaluate(f"+document.getElementById('{i}').value")
    pg.evaluate(setv, ['p-dose', 30]); pg.wait_for_timeout(200)
    check('double portion: water, bloom, time follow', (val('p-water'), val('p-bw'), val('p-target')) == (500, 90, 220), str((val('p-water'), val('p-bw'), val('p-target'))))
    check('double portion: one step coarser', pg.evaluate("readGrind()") == '4.2' and 'Double portion' in pg.inner_text('#p-link'), pg.evaluate("readGrind()") + ' ' + pg.inner_text('#p-link'))
    pg.evaluate(setv, ['p-dose', 15]); pg.wait_for_timeout(200)
    check('back to one portion restores the recipe', (val('p-water'), val('p-bw'), val('p-target')) == (250, 45, 180) and pg.evaluate("readGrind()") == '4.1')
    pg.evaluate(setv, ['p-water', 240]); pg.evaluate(setv, ['p-dose', 20]); pg.wait_for_timeout(200)
    check('your ratio is kept when the portion changes', val('p-water') == 320, str(val('p-water')))
    pg.evaluate('closeSheet()'); pg.wait_for_timeout(500)
    # picking other beans brings their recipe, at your portion
    pg.evaluate("save({ ...S.prefs, plan:{ dose:30, water:500, grind:'4.2', temp:94, bloomWater:90, bloomTime:45, targetTime:'3:40', source:'x', beanId:'nope' } })"); pg.wait_for_timeout(200)
    pg.evaluate("ACT.pickBean('bean_a')"); pg.wait_for_timeout(300)
    pb = pg.evaluate("curPlan()")
    check('picked beans: their recipe at your portion', pb.get('beanId') == 'bean_a' and pb.get('dose') == 30 and pb.get('water', 0) >= 480, str(pb))
    pg.evaluate("save({ ...S.prefs, plan:null })"); pg.wait_for_timeout(300)

    # 2d. another grinder: settings are carried over by their place in the range, never shown in the old notation
    check('Ode 4.1 on a Timemore C2 lands in its V60 zone', pg.evaluate("convertGrind('4.1', GMAP['fellow-ode-2'], GMAP['timemore-c2'])") in [str(n) for n in range(16, 21)], pg.evaluate("convertGrind('4.1', GMAP['fellow-ode-2'], GMAP['timemore-c2'])"))
    sweep = pg.evaluate("""(() => { const mod = GRINDERS.filter(g => g.kind !== 'text'), bad = []; let n = 0;
      for(const a of mod) for(const b of mod){ const za = gZone(a), zb = gZone(b); if(!za || !zb){ bad.push('no zone ' + a.id); continue; }
        const tol = Math.ceil((zb.hi - zb.lo) / Math.max(1, za.hi - za.lo)) + 1;
        for(const [i, lo, hi] of [[za.start, zb.vlo, zb.vhi], [za.vlo, zb.vlo - tol, zb.vlo + tol], [za.vhi, zb.vhi - tol, zb.vhi + tol]]){
          n++; const c = convertGrind(gStr(a, i), a, b), j = gIdx(b, c); if(j == null || j < lo || j > hi) bad.push(`${a.id} ${gStr(a, i)} → ${b.id} ${c}`); } }
      return { n, bad: bad.slice(0, 8) }; })()""")
    check(f"every grinder pair converts into the right zone ({sweep['n']} checks)", not sweep['bad'], str(sweep['bad']))
    check('a typed grinder never shows another grinder\'s number', pg.evaluate("(() => { const t = GRINDERS.find(g => g.kind === 'text'); return fitGrind('4.1', { grinderId: t.id }, 'fellow-ode-2'); })()") == '')
    pg.evaluate("save({ ...S.prefs, plan:{ setupId:'setup_a', dose:15, water:240, grind:'4', temp:94, bloomWater:45, bloomTime:45, targetTime:'3:00', source:'Adjusted by you' } })"); pg.wait_for_timeout(200)
    pg.evaluate("(() => { const o = setupById('setup_a'); save({ ...o, grinderId:'timemore-c2', grinder:'Timemore C2' }); switchSetup('setup_a', GMAP['fellow-ode-2']); })()"); pg.wait_for_timeout(300)
    g2 = pg.evaluate("curPlan().grind")
    check('switching grinder converts the queued recipe', g2 in [str(n) for n in range(13, 23)], g2)
    pg.evaluate("save({ ...S.prefs, plan:{ setupId:'setup_a', dose:15, water:240, grind:'4', temp:94, bloomWater:45, bloomTime:45, targetTime:'3:00', source:'Adjusted by you' } })"); pg.wait_for_timeout(200)
    check('an old plan from another grinder is not shown as 4 clicks', pg.evaluate("curPlan().grind") == '18', pg.evaluate("curPlan().grind"))
    pg.evaluate("(() => { const o = setupById('setup_a'); save({ ...o, grinderId:'fellow-ode-2', grinder:'Fellow Ode Gen 2' }); save({ ...S.prefs, plan:null }); })()"); pg.wait_for_timeout(300)

    # 2e. grinder picker: favourites start as your setups' grinders, search, star, switch; saved setups stay intact
    pg.evaluate("ACT.editSetup('setup_a')"); pg.wait_for_timeout(700)
    check('picker: current grinder shown', 'Fellow Ode Gen 2' in pg.inner_text('#g-cur') and pg.evaluate("document.getElementById('s-grinder').value") == 'fellow-ode-2')
    check('picker: favourites default to saved setups', pg.locator('#g-chips .gchip').count() == 1 and pg.locator('#g-chips .gchip[aria-pressed=true]').count() == 1)
    pg.fill('#g-q', 'c40'); pg.wait_for_timeout(200)
    check('picker: search by nickname', 'Comandante C40' in pg.inner_text('#g-res'), pg.inner_text('#g-res')[:120])
    pg.fill('#g-q', 'timemore c2'); pg.wait_for_timeout(200)
    check('picker: best match first', pg.evaluate("document.querySelector('#g-res [data-gpick]').dataset.gpick") == 'timemore-c2')
    pg.click('#g-res [data-gstar="timemore-c2"]'); pg.wait_for_timeout(200)
    check('picker: star adds a favourite', pg.evaluate("S.prefs.favGrinders") == ['fellow-ode-2', 'timemore-c2'] and pg.locator('#g-chips .gchip').count() == 2)
    pg.click('#g-res [data-gpick="timemore-c2"]'); pg.wait_for_timeout(300)
    check('picker: pick from results', pg.evaluate("document.getElementById('s-grinder').value") == 'timemore-c2' and 'clicks' in pg.inner_text('#s-ginfo') and pg.input_value('#g-q') == '')
    pg.click('#g-chips [data-gpick="fellow-ode-2"]'); pg.wait_for_timeout(300)
    check('picker: one tap back via favourite', pg.evaluate("document.getElementById('s-grinder').value") == 'fellow-ode-2')
    pg.click('#sheet-save'); pg.wait_for_timeout(500)
    st = pg.evaluate("setupById('setup_a')")
    check('picker: saved setup unchanged', st['grinderId'] == 'fellow-ode-2' and st['name'] == 'V60 at home' and st['kettle'] == 'Fellow Stagg EKG', str(st))
    pg.evaluate("save({ id:'setup_o', kind:'setup', created:2, name:'Office', brewer:'Kalita', grinderId:null, grinder:'My Odd Mill', grinderType:'electric' })"); pg.wait_for_timeout(200)
    pg.evaluate("ACT.editSetup('setup_o')"); pg.wait_for_timeout(700)
    check('picker: typed grinder keeps its name', pg.input_value('#s-grinder-other') == 'My Odd Mill' and pg.is_visible('#gtype') and 'Other grinder' in pg.inner_text('#g-cur'))
    pg.click('#sheet-save'); pg.wait_for_timeout(500)
    so = pg.evaluate("setupById('setup_o')")
    check('picker: typed grinder saved as before', so['grinder'] == 'My Odd Mill' and so['grinderId'] is None and so['grinderType'] == 'electric', str(so))
    pg.evaluate("remove('setup', 'setup_o'); save({ ...S.prefs, favGrinders: undefined, setupId:'setup_a' })"); pg.wait_for_timeout(300)
    pg.screenshot(path='/tmp/drawdown-picker.png')

    # 2f. each grinder keeps its own dialled-in setting for the same beans
    pg.evaluate("""(() => {
      save({ id:'brew_c2', kind:'brew', date:'2099-12-01T08:00:00Z', setupId:'setup_a', beanId:'bean_a', gid:'timemore-c2', dose:15, water:250, grind:'20', temp:94, bloomWater:45, bloomTime:45, time:180, rating:4, tags:[], notes:'', advice:null });
      save({ id:'brew_ode', kind:'brew', date:'2099-12-02T08:00:00Z', setupId:'setup_a', beanId:'bean_a', gid:'fellow-ode-2', dose:15, water:250, grind:'4.2', temp:94, bloomWater:45, bloomTime:45, time:180, rating:4, tags:[], notes:'', advice:null });
      save({ ...S.prefs, plan:null });
    })()"""); pg.wait_for_timeout(300)
    check('same beans on the Ode: your Ode setting', pg.evaluate("planFor(beanById('bean_a'), setupById('setup_a'), 15).grind") == '4.2')
    pg.evaluate("save({ ...S.prefs, plan:{ ...planFor(beanById('bean_a'), setupById('setup_a'), 15), source:'x' } })"); pg.wait_for_timeout(200)
    pg.evaluate("(() => { const o = setupById('setup_a'); save({ ...o, grinderId:'timemore-c2', grinder:'Timemore C2' }); switchSetup('setup_a', GMAP['fellow-ode-2']); })()"); pg.wait_for_timeout(300)
    check('switch to the C2: your C2 setting, not a conversion', pg.evaluate("curPlan().grind") == '20', pg.evaluate("curPlan().grind"))
    pg.evaluate("(() => { const o = setupById('setup_a'); save({ ...o, grinderId:'fellow-ode-2', grinder:'Fellow Ode Gen 2' }); switchSetup('setup_a', GMAP['timemore-c2']); })()"); pg.wait_for_timeout(300)
    check('and back to the Ode: your Ode setting again', pg.evaluate("curPlan().grind") == '4.2', pg.evaluate("curPlan().grind"))
    pg.evaluate("remove('brew', 'brew_c2'); remove('brew', 'brew_ode'); save({ ...S.prefs, plan:null })"); pg.wait_for_timeout(300)

    # 2g. finished bags: a bag not brewed in two weeks asks "Empty?"; tap the row or the button, finish, undo, brew again
    pg.evaluate("""(() => { save({ id:'bean_z', kind:'bean', created:5, name:'Old Bag', roaster:'Test', origin:'Peru' });
      save({ id:'brew_z', kind:'brew', date:new Date(Date.now() - 20 * 864e5).toISOString(), setupId:'setup_a', beanId:'bean_z', gid:'fellow-ode-2', dose:15, water:250, grind:'4.1', temp:94, bloomWater:45, bloomTime:45, time:180, rating:5, tags:[], notes:'' });
      flow.step = 0; render(); })()"""); pg.wait_for_timeout(400)
    check('idle bag: Empty? and last cup', pg.locator('.fl-stack[data-bean=bean_z] .fl-ask').inner_text() == 'Empty?' and 'Last cup 20 days ago' in pg.inner_text('.fl-stack[data-bean=bean_z]'))
    check('every bag: same row, Empty? on each', pg.locator('.fl-stack[data-bean=bean_a] .fl-ask').count() == 1 and 'Last cup' not in pg.inner_text('.fl-stack[data-bean=bean_a]'))
    pg.click('.fl-stack[data-bean=bean_a] .fl-nm'); pg.wait_for_timeout(450)
    check('a bag you brew daily opens the same way', pg.is_visible('[data-act=finishBean][data-id=bean_a]') and pg.is_visible('[data-act=keepBean][data-id=bean_a]') and pg.is_visible('.fl-stack[data-bean=bean_a] [data-act=bean]'))
    pg.click('.fl-stack[data-bean=bean_a] .fl-ask'); pg.wait_for_timeout(450)
    pg.click('.fl-stack[data-bean=bean_z] .fl-nm'); pg.wait_for_timeout(500)
    check('tap the row opens the buttons', pg.evaluate("document.querySelector('.fl-stack[data-bean=bean_z] .fl-drawer').classList.contains('on')") and pg.is_visible('[data-act=finishBean][data-id=bean_z]'))
    pg.click('.fl-stack[data-bean=bean_z] .fl-ask'); pg.wait_for_timeout(500)
    check('tap Empty? closes them again', not pg.evaluate("document.querySelector('.fl-stack[data-bean=bean_z] .fl-drawer').classList.contains('on')"))
    pg.click('.fl-stack[data-bean=bean_z] .fl-ask'); pg.wait_for_timeout(450); pg.click('[data-act=finishBean][data-id=bean_z]'); pg.wait_for_timeout(600)
    check('bag finished: off the list, in Finished bags', pg.locator('.fl-stack[data-bean=bean_z]').count() == 0 and 'Finished bags · 1' in pg.inner_text('#view') and pg.evaluate("!!beanById('bean_z').finished"))
    check('finished keeps its brews', pg.evaluate("S.brews.some(b => b.id === 'brew_z')"))
    check('undo bar shows', pg.evaluate("document.getElementById('undo').classList.contains('on')") and 'Old Bag finished' in pg.inner_text('#undo'))
    pg.click('#undo button'); pg.wait_for_timeout(500)
    check('undo puts it back', not pg.evaluate("!!beanById('bean_z').finished") and pg.locator('.fl-stack[data-bean=bean_z]').count() == 1)
    pg.click('.fl-stack[data-bean=bean_z] .fl-nm'); pg.wait_for_timeout(450); pg.click('[data-act=keepBean][data-id=bean_z]'); pg.wait_for_timeout(500)
    check('brew this: quiet for two weeks and picked', pg.evaluate("beanIdleDays(beanById('bean_z')) === null && curPlan().beanId === 'bean_z'"))
    pg.evaluate("(async () => { const b = beanById('bean_z'); await save({ ...b, keptAt: undefined }); await finishBean('bean_z'); flow.step = 0; flow.showDone = true; render(); })()"); pg.wait_for_timeout(500)
    check('finished row shows brews and best', 'Old Bag' in pg.inner_text('.fl-done') and '1 brew' in pg.inner_text('.fl-done') and '★5' in pg.inner_text('.fl-done'))
    pg.click('.fl-done [data-act=againBean]'); pg.wait_for_timeout(500)
    check('brew again: back on the shelf and picked', not pg.evaluate("!!beanById('bean_z').finished") and pg.evaluate("curPlan().beanId") == 'bean_z')
    pg.evaluate("remove('brew', 'brew_z'); remove('bean', 'bean_z'); flow.showDone = false; save({ ...S.prefs, plan:null })"); pg.wait_for_timeout(300)

    # 2b. roast level from tasting notes alone (flavour-wheel lexicon)
    NOTES = {'Jasmine, bergamot, white peach': 'light', 'Blackcurrant, hibiscus, black tea': 'light', 'Strawberry, Blueberry jam, Lemon verbena': 'light',
             'Peach, Wild Strawberry, Speculaas, Chestnut': 'medium-light', 'Red apple, honey, almond': 'medium-light',
             'Milk chocolate, caramel, hazelnut': 'medium', 'Roasted Almond, Maple Syrup & Milk Chocolate': 'medium', 'Brown sugar, cocoa, toasted nuts': 'medium',
             'Smoky, dark chocolate, molasses': 'medium-dark', 'Tobacco, cedar, bittersweet cocoa': 'medium-dark', 'Smoky, charred wood, tobacco': 'dark', 'Nothing useful here': ''}
    got = pg.evaluate("n => Object.fromEntries(Object.keys(n).map(k => [k, roastFromNotes(k)]))", NOTES)
    check('roast from tasting notes', got == NOTES, str({k: v for k, v in got.items() if v != NOTES[k]}))
    check('flavour words found', pg.evaluate("noteWords('Notes of Rosehip, candied orange & cocoa nibs').join()") == 'candied orange,cocoa nibs,rosehip', pg.evaluate("noteWords('Notes of Rosehip, candied orange & cocoa nibs').join()"))

    # 3. quick tip without AI moves the Ode one click finer
    check('rule tip', pg.evaluate("ruleAdvice(brewById('brew_a'), setupById('setup_a')).next.grind") == '3.2')

    # 4. sheet closes on drag
    pg.evaluate("openBrewDetail('brew_a')"); pg.wait_for_timeout(700)
    box = pg.locator('#sheet-top').bounding_box(); x = box['x'] + box['width'] / 2; y = box['y'] + 20
    pg.mouse.move(x, y); pg.mouse.down(); pg.mouse.move(x, y + 120, steps=4); pg.mouse.move(x, y + 300, steps=4); pg.mouse.up(); pg.wait_for_timeout(700)
    check('drag closes sheet', pg.evaluate("document.getElementById('sheet').hidden"))

    # 4b. brew sheet: long content scrolls instead of being squashed; a failing AI still gives a tip
    pg.evaluate("save({ ...brewById('brew_a'), notes: 'Not sure yet. When it cools down more it gets sweeter but there is a dry finish that lingers. '.repeat(4) })"); pg.wait_for_timeout(200)
    pg.evaluate("openBrewDetail('brew_a')"); pg.wait_for_timeout(700)
    sq = pg.evaluate("[...document.querySelectorAll('#sheet-body > *')].filter(el => el.scrollHeight > el.clientHeight + 2).map(el => el.className)")
    check('sheet blocks never squashed', not sq, str(sq))
    check('sheet scrolls', pg.evaluate("(b => b.scrollHeight > b.clientHeight)(document.getElementById('sheet-body'))"))
    pg.evaluate("AI = Object.assign(async () => { throw { code:'ai_failed', reason:'credit' }; }, { json: async () => { throw { code:'ai_failed', reason:'credit' }; } }); 0")
    pg.evaluate("getAdvice('brew_a').then(() => 1, e => 'ERR ' + JSON.stringify(e))"); pg.wait_for_timeout(800)
    check('AI failure falls back to a tip', pg.evaluate("!!brewById('brew_a').advice?.next && /out of credit/.test(brewById('brew_a').advice.fallback || '')"), str(pg.evaluate("brewById('brew_a').advice")))
    pg.screenshot(path='/tmp/drawdown-detail.png')
    pg.evaluate("AI = null; void save({ ...brewById('brew_a'), advice:null, notes:'Bright' }); closeSheet()"); pg.wait_for_timeout(500)

    # 5c. two pages: tap the Journal title, swipe back, flick over; the page you're not on is small and soft
    pg.goto(URL + '#brew'); pg.wait_for_timeout(700)
    pg.click('#tab1'); pg.wait_for_timeout(120)
    mid = pg.evaluate("[getComputedStyle(document.getElementById('jr')).filter, getComputedStyle(document.getElementById('view')).filter]")
    check('journal slides in blurred, brew sinks blurred', all('blur' in m for m in mid), str(mid))
    pg.wait_for_timeout(1500)
    check('journal opens full screen', pg.evaluate("J.p") == 1 and pg.locator('#jrv .seg').is_visible() and location_hash(pg) == '#journal'
          and pg.evaluate("getComputedStyle(document.getElementById('jr')).filter") == 'none')
    check('inactive title is smaller and soft', 'blur' in pg.evaluate("getComputedStyle(document.getElementById('tab0')).filter"))
    pg.mouse.move(80, 500); pg.mouse.down(); pg.mouse.move(200, 500, steps=6); pg.mouse.move(330, 500, steps=6); pg.mouse.up(); pg.wait_for_timeout(1500)
    check('swipe right goes back to brewing', pg.evaluate("J.p") == 0 and not pg.locator('#jr').is_visible() and location_hash(pg) != '#journal')
    pg.mouse.move(320, 500); pg.mouse.down(); pg.mouse.move(290, 500, steps=3); pg.mouse.move(230, 500, steps=3); pg.mouse.up(); pg.wait_for_timeout(1500)
    check('flick left opens journal', pg.evaluate("J.p") == 1)
    pg.click('#tab0'); pg.wait_for_timeout(1500)
    check('tap Next cup goes back', pg.evaluate("J.p") == 0)
    pg.click('#tab1'); pg.wait_for_timeout(1500)
    pg.evaluate("window.__pp=[]; (function rec(){ window.__pp.push(J.p); if(window.__pp.length < 90) requestAnimationFrame(rec); })()")
    pg.mouse.move(60, 500); pg.mouse.down(); pg.mouse.move(150, 500, steps=4); pg.mouse.move(300, 500, steps=4); pg.mouse.up(); pg.wait_for_timeout(1600)
    pp = pg.evaluate("window.__pp"); i = max(range(len(pp)), key=lambda j: -pp[j]) if pp else 0
    jumps = [round(pp[j + 1] - pp[j], 3) for j in range(len(pp) - 1) if pp[j + 1] - pp[j] > .02]
    check('swipe back never jumps forward', not jumps and pg.evaluate("J.p") == 0, str(jumps))

    # 5a. bean palettes from real bag photos + journal calendar
    import base64, io
    from PIL import Image as _I
    def thumb(f):
        im = _I.open(os.path.join(ROOT, 'drawdown', 'tests', 'labels', f)).convert('RGB'); im.thumbnail((360, 360)); bio = io.BytesIO(); im.save(bio, 'JPEG', quality=80)
        return 'data:image/jpeg;base64,' + base64.b64encode(bio.getvalue()).decode()
    pals = {f: pg.evaluate('src => paletteFromImage(src)', thumb(f)) for f in ['bombe.jpg', 'motto.jpg', 'sogongera.png']}
    check('palette from bag photos', all(p and 3 <= len(p) <= 5 for p in pals.values()), str(pals))
    pg.evaluate("""([a, b, c]) => {
      const mk = (id, name, photo, notes) => save({ id, kind:'bean', created: Date.now(), name, photo, flavourNotes: notes });
      mk('bean_b', 'Bombe', a); mk('bean_c', 'Motto', b); mk('bean_d', 'Sogongera', c, 'blackcurrant, hibiscus');
      const days = [[3,'bean_b',4],[3,'bean_c',3],[6,'bean_c',5],[9,'bean_d',4],[12,'bean_b',3],[14,'bean_d',5],[16,'bean_a',3]];
      days.forEach(([d, bean, r], i) => save({ id:'brew_c' + i, kind:'brew', date: new Date(2026, 10, d, 8).toISOString(), setupId:'setup_a', beanId: bean, dose:15, water:250, grind:'4.1', temp:94, time:180, rating:r, tags:[] }));
    }""", [thumb('bombe.jpg'), thumb('motto.jpg'), thumb('sogongera.png')])
    pg.wait_for_timeout(300)
    pg.evaluate("Promise.all(S.beans.map(b => ensurePalette(b.id)))"); pg.wait_for_timeout(1200)
    check('beans got palettes', all(pg.evaluate("S.beans.filter(b => b.photo).map(b => (b.palette||[]).length)")), str(pg.evaluate("S.beans.map(b => b.palette)")))
    pg.goto(URL + '#journal'); pg.wait_for_timeout(700)
    pg.evaluate("calMonth = new Date(2026, 10, 1)"); pg.click('[data-act=seg][data-id=cal]'); pg.wait_for_timeout(700)
    nov_days = pg.evaluate("new Set(S.brews.filter(b => { const d = new Date(b.date); return d.getFullYear() === 2026 && d.getMonth() === 10; }).map(b => new Date(b.date).getDate())).size")
    check('calendar paints brew days', pg.locator('.cal-d.has').count() == nov_days and nov_days >= 7 and pg.locator('.cal-d.has .cal-c').count() >= 8, str(pg.locator('.cal-d.has').count()))
    pg.screenshot(path='/tmp/drawdown-calendar.png', full_page=True)
    pg.click('.cal-d.has >> nth=0'); pg.wait_for_timeout(300)
    check('tap a day lists its brews', pg.locator('#jbody .cell[data-act=brew]').count() == 2)
    check('tapping a day only moves that day', not pg.evaluate("document.querySelector('.cal-grid').classList.contains('anim')") and pg.locator('.cal-d.sel').count() == 1)
    pg.click('[data-act=calMove][data-id="-1"]'); pg.wait_for_timeout(200)
    check('month navigation', 'October' in pg.inner_text('.cal-m'))

    # 5. journal renders
    pg.goto(URL + '#journal'); pg.wait_for_timeout(800); pg.click('[data-act=seg][data-id=all]'); pg.wait_for_timeout(400); pg.screenshot(path='/tmp/drawdown-journal.png')
    check('journal lists brews', pg.locator('.cell[data-act=brew]').count() >= 2)
    # 5b. settings: version + update check
    pg.goto(URL + '#brew'); pg.wait_for_timeout(700)
    pg.click('[data-act=settings]'); pg.wait_for_timeout(700)
    ver = pg.evaluate('APP_VERSION')
    check('sounds toggle', 'Sounds' in pg.inner_text('#sheet-body'))
    pg.click('#snd'); check('sound off persists', pg.evaluate("localStorage.getItem('drawdown-sound')") == 'off'); pg.click('#snd')
    check('settings shows version', ver in pg.inner_text('#sheet-body'), ver)
    check('signed out: offers Google sign-in, saves on this device', 'Sign in with Google' in pg.inner_text('#sheet-body') and 'This device' in pg.inner_text('#sheet-body'))
    pg.click('[data-act=checkUpdate]'); pg.wait_for_timeout(900)
    check('update check says latest', 'latest version' in pg.inner_text('#upd'), pg.inner_text('#upd'))
    pg.screenshot(path='/tmp/drawdown-settings.png')
    check('no page errors (web)', not errs, '; '.join(errs))

    # 6. AI scan inside Claude: call starts inside the tap
    from PIL import Image
    img = os.path.join(tempfile.gettempdir(), 'drawdown-bag.jpg'); Image.new('RGB', (1200, 1600), (200, 120, 60)).save(img)
    pg2, errs2 = page(MOCK_AI)
    pg2.goto(URL + '#beans'); pg2.wait_for_timeout(700)
    pg2.set_input_files('#pick', img); pg2.wait_for_timeout(1000)
    pg2.click('[data-act=readLabel]'); pg2.wait_for_timeout(700)
    calls = pg2.evaluate('window.__calls')
    check('AI call inside tap', bool(calls) and calls[0]['active'] is True and calls[0]['images'] == 1, str(calls))
    check('scan fills bean form', pg2.evaluate("document.getElementById('b-name')?.value") == 'Kochere')
    check('no page errors (AI)', not errs2, '; '.join(errs2))
    # 7. web version (no Claude): on-device label reader fills the form + starter recipe
    _rd = __import__('datetime').date.today() - __import__('datetime').timedelta(days=10)   # fresh beans, so the recipe doesn't shift with the calendar
    MOCK_OCR = "window.Tesseract={recognize:(s,l,o)=>{o.logger({status:'recognizing text',progress:.5});return Promise.resolve({data:{text:%s,lines:%s}});}};" % (
        json.dumps("FINCA EL PARAISO\nRoasted by Example Coffee Roasters\nColombia · Cauca\nProcess: Anaerobic washed\nVariety: Pink Bourbon, Caturra\nAltitude 1.850 masl\nTasting notes: strawberry, lychee, rose\nRoasted on " + _rd.strftime("%d/%m/%Y")),
        json.dumps([{"text": "FINCA EL PARAISO", "confidence": 90, "bbox": {"x0": 0, "y0": 0, "x1": 800, "y1": 120}}]))
    pg3, errs3 = page(MOCK_OCR)
    pg3.goto(URL + '#beans'); pg3.wait_for_timeout(700)
    pg3.set_input_files('#pick', img); pg3.wait_for_timeout(1000)
    pg3.click('[data-act=readLabel]'); pg3.wait_for_timeout(900)
    got = {k: pg3.evaluate(f"document.getElementById('{k}')?.value") for k in ['b-name', 'b-origin', 'b-process', 'b-date']}
    check('web label reader', got == {'b-name': 'Finca El Paraiso', 'b-origin': 'Cauca, Colombia', 'b-process': 'Anaerobic washed', 'b-date': _rd.isoformat()}, str(got))
    pg3.click('#sheet-save'); pg3.wait_for_timeout(700)
    # strawberry/lychee/rose with no roast printed → guessed light (a click finer), anaerobic → a click coarser
    check('web starter recipe', pg3.evaluate("Object.values(S.beans.find(b => b.name === 'Finca El Paraiso').recipes)[0]?.grind") == '4.1')
    check('no page errors (web scan)', not errs3, '; '.join(errs3))

    # 8. real bag photos through the full scan: canvas prep in Chrome, OCR by the tesseract engine, rules → recipe
    MOCK_TESS = "window.__psm='3';window.Tesseract={createWorker:async(l,n,o)=>({setParameters:async p=>{window.__psm=p.tessedit_pageseg_mode;},recognize:async c=>{o.logger({status:'recognizing text',progress:.5});const r=await fetch('/__ocr',{method:'POST',headers:{'X-Psm':window.__psm},body:c.toDataURL('image/png')});return {data:await r.json()};},terminate:async()=>{}})};"
    LABELS = [
      ('sogongera.png', {'b-name': 'Sogongera', 'b-roaster': 'Stean’s Beans', 'b-origin': 'Rwanda', 'b-process': 'Experimental', 'b-roast': 'medium-light'},
       {'dose': 15, 'water': 250, 'grind': '4.1', 'temp': 93}),
      ('motto.jpg', {'b-name': 'Motto', 'b-roaster': 'Stooker', 'b-origin': '75% Minas Gerais, Brazil / 25% Tolima, Colombia', 'b-process': 'Natural & Washed', 'b-roast': 'medium'},
       {'dose': 15, 'water': 240, 'grind': '4.2', 'temp': 91}),
      ('bombe.jpg', {'b-name': 'Bombe', 'b-process': 'Natural', 'b-date': '2026-10-12', 'b-roast': 'light'},
       {'dose': 15, 'water': 240, 'grind': '4', 'temp': 94, 'bloomTime': 30}),
    ]
    want_top = {'sogongera.png': ['Light', 'Fermented'], 'motto.jpg': ['Medium', 'Natural'], 'bombe.jpg': ['Light', 'Natural']}
    notes_want = {'sogongera.png': 'Peach, Wild Strawberry, Speculaas, Chestnut', 'motto.jpg': 'Roasted Almond, Maple Syrup & Milk Chocolate', 'bombe.jpg': 'Strawberry, Blueberry jam, Lemon verbena'}
    for fn, want, rec in LABELS:
        pg4, errs4 = page(MOCK_TESS)
        pg4.clock.set_fixed_time('2026-11-17T20:00:00')
        pg4.goto(URL + '#beans'); pg4.wait_for_timeout(700)
        pg4.set_input_files('#pick', os.path.join(ROOT, 'drawdown', 'tests', 'labels', fn)); pg4.wait_for_timeout(1200)
        pg4.click('[data-act=readLabel]')
        pg4.wait_for_selector('#b-name', timeout=180000); pg4.wait_for_timeout(300)
        got = {k: pg4.evaluate(f"document.getElementById('{k}')?.value") for k in want}
        flav = pg4.evaluate("document.getElementById('b-flav')?.value")
        check(f'label {fn}: fields', got == want, f'{got} · notes: {flav}')
        check(f'label {fn}: tasting notes', flav == notes_want[fn], flav)
        pg4.click('#sheet-save'); pg4.wait_for_timeout(700)
        r = pg4.evaluate("(n => { const b = S.beans.find(b => b.name === n); return b ? Object.values(b.recipes || {})[0] || {} : {}; })", want['b-name'])
        check(f'label {fn}: recipe', all(r.get(k) == v for k, v in rec.items()), str({k: r.get(k) for k in list(rec) + ['why']}))
        # beans detail (Label layout): roast tabs + process on top, recipe code matches
        top = pg4.evaluate("[...document.querySelectorAll('#sheet-body .bk-key .on')].map(e => e.textContent)")
        code = pg4.inner_text('#bk-code') if pg4.locator('#bk-code').count() else ''
        check(f'label {fn}: detail shows roast + process', top == want_top[fn] and code.startswith(f"15/{rec['water']} · G{rec['grind']} · {rec['temp']}°"), f'{top} · {code}')
        pg4.screenshot(path=f'/tmp/drawdown-bean-{fn.split(".")[0]}.png')
        if fn == 'bombe.jpg':
            pg4.click('#sheet-body .bk-tabs [data-v=dark]'); pg4.wait_for_timeout(400)
            check('detail: roast tab redoes recipe', pg4.inner_text('#bk-code') != code and 'Set by you' in pg4.inner_text('.bk-key'), pg4.inner_text('#bk-code'))
            pg4.click('#sheet-body [data-act=beanOrigin]'); pg4.wait_for_timeout(300)
            pg4.click('#sheet-body [data-act=originPick][data-v=Kenya]'); pg4.click('#origin-form button[type=submit]'); pg4.wait_for_timeout(500)
            ob = pg4.evaluate("S.beans.find(b => b.name === 'Bombe')")
            check('detail: add origin by hand', ob['origin'] == 'Kenya' and 'Kenya' in pg4.inner_text('.bk-card') and not pg4.locator('#origin-form').count(), ob['origin'])
            pg4.click('#sheet-body .bk-seg [data-v=washed]'); pg4.wait_for_timeout(400)
            ob = pg4.evaluate("S.beans.find(b => b.name === 'Bombe')")
            check('detail: washed Kenyan gets hotter', ob['process'] == 'Washed' and '+1°' in pg4.inner_text('.bk-key'), pg4.inner_text('.bk-key'))
            pg4.screenshot(path='/tmp/drawdown-bean-edited.png')
        check(f'label {fn}: no page errors', not errs4, '; '.join(errs4))
    # 9. account (Supabase stubbed): sign-in, moving guest brews, sync, AI through the ask function
    STUB = 'https://stub.supabase.co'
    INIT = "window.DRAWDOWN_SUPA={url:'%s',key:'pk_test'};" % STUB
    server, calls = {}, []
    def stub(route):
        req = route.request; url = req.url; path = url.split(STUB, 1)[1]
        calls.append((req.method, path.split('?')[0], req.post_data or ''))
        js = lambda body, st=200: route.fulfill(status=st, content_type='application/json', body=json.dumps(body))
        if '/auth/v1/token' in path:
            return js({'access_token': 'at2', 'refresh_token': 'rt2', 'expires_in': 3600, 'user': {'id': 'u1', 'email': 'jeroen@example.com'}})
        if path.startswith('/auth/v1/logout'): return route.fulfill(status=204, body='')
        if path.startswith('/rest/v1/rpc/am_i_allowed'): return js(True)
        if path.startswith('/rest/v1/docs'):
            if req.method == 'GET': return js([{'id': k, 'data': v} for k, v in server.items()])
            if req.method == 'POST':
                body = json.loads(req.post_data); body = body if isinstance(body, list) else [body]
                for r in body: server[r['id']] = r['data']
                return route.fulfill(status=201, body='')
            if req.method == 'DELETE':
                server.pop(re.search(r'id=eq\.([^&]+)', path).group(1), None); return route.fulfill(status=204, body='')
        if path.startswith('/functions/v1/ask'):
            return js({'text': json.dumps({'bean': {'name': 'Kochere', 'roaster': 'Test', 'origin': 'Ethiopia', 'process': 'Washed', 'roastLevel': 'light', 'roastDate': ''}, 'recipe': {'dose': 15, 'water': 250, 'grind': '4.1', 'temp': 94, 'bloomWater': 45, 'bloomTime': 45, 'targetTime': '3:00'}})})
        return js({'error': 'unknown'}, 404)
    SESSION = {'access_token': 'at1', 'refresh_token': 'rt1', 'expires_at': 4102444800, 'user': {'id': 'u1', 'email': 'jeroen@example.com'}}
    pg5 = b.new_page(viewport={"width": 390, "height": 844}, device_scale_factor=2, has_touch=True)
    errs5 = []; pg5.on('pageerror', lambda e: errs5.append(str(e)))
    pg5.add_init_script(INIT); pg5.route(STUB + '/**', stub)
    pg5.goto(URL); pg5.evaluate(f"localStorage.setItem('brewlog-v1', JSON.stringify({json.dumps(SEED)})); localStorage.setItem('drawdown-auth', JSON.stringify({json.dumps(SESSION)}))")
    pg5.reload(); pg5.wait_for_timeout(1500)
    check('account: guest brews move to the account', set(server) == set(SEED), str(sorted(server)))
    check('account: syncing', pg5.evaluate('syncState') == 'supa' and pg5.evaluate('store.mode') == 'supa')
    pg5.click('[data-act=settings]'); pg5.wait_for_timeout(600)
    st5 = pg5.inner_text('#sheet-body')
    check('account: settings shows who', 'jeroen@example.com' in st5 and 'Sign out' in st5 and 'Your account' in st5 and 'via your account' in st5, st5[:200])
    pg5.evaluate('closeSheet()'); pg5.wait_for_timeout(500)
    pg5.evaluate("save({...brewById('brew_a'), notes:'Synced'})"); pg5.wait_for_timeout(400)
    check('account: edits reach the server', server['brew_a']['notes'] == 'Synced')
    pg5.evaluate("remove('bean', 'bean_a')"); pg5.wait_for_timeout(400); pg5.reload(); pg5.wait_for_timeout(1500)
    check('account: a deleted bean stays deleted after reopening', 'bean_a' not in server and pg5.evaluate("S.beans.some(b => b.id === 'bean_a')") is False, str(sorted(server)))
    # an older version (no record yet) left guest docs behind: they must not come back either
    pg5.evaluate("localStorage.removeItem('drawdown-moved')"); pg5.reload(); pg5.wait_for_timeout(1500)
    check('account: upgrade does not resurrect deleted docs', 'bean_a' not in server, str(sorted(server)))
    pg5.goto(URL + '#beans'); pg5.wait_for_timeout(1200)
    pg5.set_input_files('#pick', img); pg5.wait_for_timeout(1000)
    pg5.click('[data-act=readLabel]'); pg5.wait_for_timeout(1200)
    ask = [c for c in calls if c[1] == '/functions/v1/ask']
    check('account: AI label reading through ask', len(ask) == 1 and len(json.loads(ask[0][2])['images']) == 1 and pg5.evaluate("document.getElementById('b-name')?.value") == 'Kochere', str(len(ask)))
    check('account: no page errors', not errs5, '; '.join(errs5))
    # Google sign-in coming back with ?code (PKCE)
    pg6 = b.new_page(viewport={"width": 390, "height": 844}); errs6 = []; pg6.on('pageerror', lambda e: errs6.append(str(e)))
    pg6.add_init_script(INIT); pg6.route(STUB + '/**', stub)
    pg6.goto(URL); pg6.evaluate("localStorage.clear(); localStorage.setItem('drawdown-pkce', 'verifier123')")
    calls.clear(); pg6.goto(URL + '?code=abc123'); pg6.wait_for_timeout(1500)
    tok = [c for c in calls if c[1] == '/auth/v1/token']
    check('sign-in: code swapped for a session', bool(tok) and json.loads(tok[0][2]) == {'auth_code': 'abc123', 'code_verifier': 'verifier123'} and pg6.evaluate("JSON.parse(localStorage.getItem('drawdown-auth')).user.email") == 'jeroen@example.com' and 'code=' not in pg6.url, pg6.url)
    # Google sign-in refused: friendly words, never the raw error
    pg6.evaluate("localStorage.removeItem('drawdown-auth')")
    pg6.goto(URL + '?error=server_error&error_description=Database+error+saving+new+user'); pg6.wait_for_timeout(1500)
    txt = pg6.inner_text('body')
    check('sign-in: not on the list', 'isn’t on the list' in txt and 'Database error' not in txt and 'error=' not in pg6.url, pg6.url)
    pg6.screenshot(path='/tmp/drawdown-signin.png')
    check('sign-in: no page errors', not errs6, '; '.join(errs6))

    # 7. year review (v1.32): bar on Next cup 20 Dec – 31 Jan, Pour story built from your own brews, Journal row, share picture
    WR_BEANS = [
      ('bog', 'Bogalech', '', ['#ead7c8','#85756c','#564947','#26252a','#e6967b']), ('ste', "Stean's", 'Kivu', ['#b9b5a8','#e9e6d6','#b58849','#8c877b','#e5b976']),
      ('var', 'VARIETAL Sa', 'Colombia', ['#dbc7ab','#8a4538','#070605','#f4ead8','#b66859']), ('sog', 'Sogongera Limited Edition', 'Rwanda', ['#d8d5c9','#aba79a','#984846','#cb7975','#e9a889']),
      ('str', 'Strawberry, Blue, derry lam,', '', ['#f2f3ed','#bbb8ad','#3b352b','#8a8985','#5a5755']), ('hew', 'Hewa', 'Rwanda', ['#b9b9b4','#e9e4da','#997667','#dab679','#6a534a'])]
    WR_BREWS = [
      ("2026-11-17T22:48:09Z","str",15,250,"21",94,140,4,["fruity","balanced","sour","muddy"],"c40",""), ("2026-11-18T06:06:35Z","sog",15,250,"4.1",93,182,5,["sweet","balanced","chocolatey","sour"],"ode","Maybe a little bit too sour. Next time try 4 clicks"),
      ("2026-11-18T07:51:50Z","str",15,250,"21",94,185,4,["chocolatey","juicy"],"c40",""), ("2026-11-19T06:29:12Z","ste",15,240,"4.1",94,215,3,["thin","astringent"],"ode","Not sure yet. When it cools down more it shows some flavour but it’s not there yet"),
      ("2026-11-20T07:59:21Z","ste",15,240,"4.2",94,210,4,["balanced","sweet","fruity"],"ode","It’s good but not very special like the tasting notes that are on the bag"), ("2026-11-20T14:57:50Z","ste",15,240,"3.2",94,139,3,["bitter","muddy"],"ode","Ode at 3.2 is too much"),
      ("2026-11-21T07:51:51Z","sog",15,240,"4",94,164,5,["sweet","fruity","floral","juicy"],"ode",""), ("2026-11-24T06:17:51Z","sog",15,240,"4",94,182,5,["sweet","balanced","fruity","floral","juicy","chocolatey"],"ode","Perfect"),
      ("2026-12-01T06:19:42Z","ste",30,480,"4.1",94,344,4,["sweet","balanced","fruity","chocolatey","juicy"],"ode",""), ("2026-12-12T09:51:22Z","sog",15,240,"4",94,431,0,["thin"],"ode",""),
      ("2026-12-20T08:17:53Z","hew",15,240,"4",96,215,4,["juicy","chocolatey"],"ode","Can’t quite taste the ripe pineapple aspect of it, but besides that it’s a decent cup of coffee"),
      ("2026-12-21T06:22:13Z","hew",15,240,"4.2",94,201,5,["juicy","sweet","balanced"],"ode",""), ("2026-12-27T14:24:00Z","var",13,210,"5",92,191,2,["thin"],"ode","People possession website says it starts at 5 clicks at 92 degrees C")]
    def wr_seed(brews=WR_BREWS, beans=WR_BEANS):
        d = {"ode": {"id": "ode", "kind": "setup", "created": 1, "name": "V60 · Ode", "brewer": "Hario V60", "grinderId": "fellow-ode-2", "grinder": "Fellow Ode Gen 2"},
             "c40": {"id": "c40", "kind": "setup", "created": 2, "name": "V60 · C40", "brewer": "Hario V60", "grinderId": "comandante-c40", "grinder": "Comandante C40"},
             "prefs": {"id": "prefs", "kind": "prefs", "setupId": "ode", "plan": None}}
        for i, (bid, name, origin, pal) in enumerate(beans): d['b_' + bid] = {"id": 'b_' + bid, "kind": "bean", "created": 10 + i, "name": name, "origin": origin, "process": "Washed", "palette": pal}
        for i, (date, bid, dose, water, grind, temp, time, rating, tags, st, note) in enumerate(brews):
            d[f'w{i}'] = {"id": f'w{i}', "kind": "brew", "date": date, "setupId": st, "beanId": 'b_' + bid if bid else None, "gid": {"ode": "fellow-ode-2", "c40": "comandante-c40", "x": "none"}.get(st),
                          "dose": dose, "water": water, "grind": grind, "temp": temp, "time": time, "rating": rating, "tags": tags, "notes": note}
        return d
    def wr_page(when, seed=None, extra='', motion='no-preference'):
        ctx = b.new_context(viewport={"width": 390, "height": 844}, device_scale_factor=2, has_touch=True, timezone_id='Europe/Amsterdam', reduced_motion=motion)
        pg = ctx.new_page(); errs = []; pg.on('pageerror', lambda e: errs.append(str(e)))
        pg.clock.set_fixed_time(when)
        pg.add_init_script(f"if(location.protocol.startsWith('http') && !sessionStorage.getItem('seeded')){{ localStorage.setItem('brewlog-v1', JSON.stringify({json.dumps(seed or wr_seed())})); {extra} sessionStorage.setItem('seeded', '1'); }}")
        pg.goto(URL); pg.wait_for_timeout(1000)
        return pg, errs, ctx
    pg7, errs7, ctx7 = wr_page('2027-01-01T10:00:00+01:00')
    check('year: bar shows on 1 Jan', pg7.locator('.wr-bar').count() == 1 and 'Your 2026 in coffee' in pg7.inner_text('.wr-bar') and '13 CUPS' in pg7.inner_text('.wr-bar').upper(), pg7.inner_text('#view')[:120])
    pg7.screenshot(path='/tmp/drawdown-year-bar.png')
    ids = pg7.evaluate("(() => { const s = WR.stats(2026); return { cups: s.cups, bags: s.bags.length, top: s.bags[0].n, moves: s.moves, grinder: s.gr.g.id, fin: s.gr.finest.b.grind, flav: s.tagc[0][0], team: s.sour > s.bitter, origins: s.origins.length, mystery: s.mystery }; })()")
    check('year: numbers from your brews', ids == {'cups': 13, 'bags': 5, 'top': 4, 'moves': 7, 'grinder': 'fellow-ode-2', 'fin': '3.2', 'flav': 'balanced', 'team': True, 'origins': 3, 'mystery': 1}, str(ids))
    pg7.click('.wr-go'); pg7.wait_for_timeout(1400)
    check('year: opens full screen on #year', pg7.locator('#wr:not([hidden]) .w-card.on').count() == 1 and location_hash(pg7) == '#year')
    music_req = []
    check('year: jazz plays under the story', pg7.evaluate('WR.music.playing') and pg7.evaluate('WR.music.on'), str(pg7.evaluate('WR.music')))
    pg7.mouse.move(200, 760); pg7.mouse.down(); pg7.wait_for_timeout(700); lp_held = pg7.evaluate('WR.music.lp'); pg7.mouse.up(); pg7.wait_for_timeout(1200); lp_free = pg7.evaluate('WR.music.lp')
    check('year: holding muffles the music, letting go opens it up', lp_held < 1500 and lp_free > 9000, f'{lp_held} → {lp_free}')
    pg7.click('#wr [data-w=music]'); pg7.wait_for_timeout(300)
    check('year: speaker turns the music off, remembered', pg7.evaluate('WR.music.playing') is False and pg7.evaluate("localStorage.getItem('drawdown-wr-music')") == 'off')
    pg7.click('#wr [data-w=music]'); pg7.wait_for_timeout(600)
    check('year: and on again', pg7.evaluate('WR.music.playing') and pg7.evaluate("localStorage.getItem('drawdown-wr-music')") == 'on')
    pg7.evaluate('WR.player.show(0, -1)'); pg7.wait_for_timeout(1500)
    cards = pg7.evaluate('WR.player.ids')
    check('year: every card has enough data', cards == ['intro','cups','time','quiz','top','type','clock','grind','ext','words','flavour','team','mosaic','pass','outro'], ','.join(cards))
    check('year: intro', '2026,' in pg7.inner_text('#wr .w-cur') and pg7.locator('#wr canvas.w-beans').count() == 1)
    pg7.screenshot(path='/tmp/drawdown-year-intro.png')
    box = pg7.locator('#wr .w-st').bounding_box(); tap = lambda fx: pg7.mouse.click(box['x'] + box['width'] * fx, box['y'] + 700)
    tap(.8); pg7.wait_for_timeout(1700)
    check('year: tap right → next card, pours', pg7.evaluate('WR.player.i') == 1 and '13' in pg7.get_attribute('#wr .w-cur .w-odo', 'aria-label') and pg7.locator('#wr .w-card').count() == 1)
    tap(.1); pg7.wait_for_timeout(1500)
    check('year: tap left → back', pg7.evaluate('WR.player.i') == 0)
    for _ in range(3): tap(.8); pg7.wait_for_timeout(70)
    pg7.wait_for_timeout(1500)
    check('year: fast taps never stack', pg7.evaluate('WR.player.i') == 3 and pg7.locator('#wr .w-card').count() == 1, str(pg7.evaluate('WR.player.i')))
    pg7.wait_for_timeout(7800)
    check('year: quiz waits for an answer', pg7.evaluate('WR.player.i') == 3)
    opts = pg7.locator('#wr .w-qo').all_inner_texts()
    check('year: quiz offers the winner and two that lost', len(opts) == 3 and any('Sogongera' in o for o in opts) and not any("Stean" in o for o in opts), str(opts))
    pg7.locator('#wr .w-qo', has_text='Sogongera').click(); pg7.wait_for_timeout(700)
    check('year: quiz answer knows about the tie', 'Obviously' in pg7.inner_text('#wr .w-quip') and 'Joint first' in pg7.inner_text('#wr .w-quip'), pg7.inner_text('#wr .w-quip'))
    pg7.mouse.move(box['x'] + 200, box['y'] + 760); pg7.mouse.down(); pg7.wait_for_timeout(500)
    held = pg7.evaluate("document.querySelector('#wr').classList.contains('w-paused')"); pg7.wait_for_timeout(4200)
    check('year: hold pauses', held and pg7.evaluate('WR.player.i') == 3)
    pg7.mouse.up(); pg7.wait_for_timeout(300)
    shots, html7 = {}, {}
    for n, name in [(7, 'grind'), (9, 'words'), (10, 'flavour'), (13, 'pass')]:
        pg7.evaluate(f'WR.player.show({n}, 1)'); pg7.wait_for_timeout(2900); shots[name] = pg7.inner_text('#wr .w-cur'); html7[name] = pg7.evaluate("document.querySelector('#wr .w-cur').innerHTML")
        pg7.screenshot(path=f'/tmp/drawdown-year-{name}.png')
    check('year: grind chart pins your note to your Ode numbers', 'Ode at 3.2 is too much' in html7['grind'] and '>G4<' in html7['grind'] and '>G5<' in html7['grind'] and 'LAST CUP · G5' in html7['grind'])
    check('year: grind card', '7 times' in shots['grind'], shots['grind'][:80])
    check('year: your words', 'Perfect' in shots['words'] and '18 WORDS' in shots['words'].upper(), shots['words'][:120])
    check('year: flavour of the year', 'Balanced.' in shots['flavour'] and '6 of 13 cups' in shots['flavour'], shots['flavour'][:80])
    check('year: passport', 'Three origins' in shots['pass'] and 'RWANDA' in shots['pass'] and 'MYSTERY' in shots['pass'], shots['pass'][:120])
    pg7.evaluate('WR.player.show(14, 1)'); pg7.wait_for_timeout(2600)
    out = pg7.inner_text('#wr .w-cur')
    check('year: the end, with your best cup', '13 cups. 5 bags. 3 origins.' in out and 'SOGONGERA' in out and 'Try something from Kenya.' in out, out[:160])
    pg7.screenshot(path='/tmp/drawdown-year-outro.png')
    pg7.wait_for_timeout(2500)
    check('year: share picture ready', pg7.evaluate('WR.shareFile && WR.shareFile.type === "image/png" && WR.shareFile.size > 20000'), str(pg7.evaluate('WR.shareFile && WR.shareFile.size')))
    pg7.evaluate("() => { window.__shared = null; navigator.canShare = d => !!(d && d.files && d.files.length); navigator.share = d => { window.__shared = { n: d.files.length, name: d.files[0].name, type: d.files[0].type }; return Promise.resolve(); }; }")
    pg7.click('#wr [data-w=share]'); pg7.wait_for_timeout(300)
    check('year: share opens the share sheet with the picture', pg7.evaluate('window.__shared') == {'n': 1, 'name': 'drawdown-2026.png', 'type': 'image/png'}, str(pg7.evaluate('window.__shared')))
    png = pg7.evaluate("(async () => { const b = WR.shareFile; const r = new FileReader(); return await new Promise(res => { r.onload = () => res(r.result); r.readAsDataURL(b); }); })()")
    import base64; open('/tmp/drawdown-year-share.png', 'wb').write(base64.b64decode(png.split(',', 1)[1]))
    pg7.click('#wr [data-w=close]'); pg7.wait_for_timeout(1300)
    check('year: close drains back to Next cup', pg7.evaluate('WR.isOpen') is False and location_hash(pg7) in ('', '#brew'), location_hash(pg7))
    check('year: the music stops with it', pg7.evaluate('WR.music.playing') is False)
    check('year: after watching, the bar stays on Next cup to watch again', 'WATCH AGAIN' in pg7.inner_text('.wr-bar').upper())
    pg7.reload(); pg7.wait_for_timeout(1000)
    check('year: still there after reopening the app', 'WATCH AGAIN' in pg7.inner_text('.wr-bar').upper())
    pg7.screenshot(path='/tmp/drawdown-year-again.png')
    pg7.evaluate('openJournal()'); pg7.wait_for_timeout(900)
    check('year: not in the Journal any more', pg7.locator('#jrv .wr-row').count() == 0 and 'in coffee' not in pg7.inner_text('#jrv'))
    pg7.evaluate('closeJournal()'); pg7.wait_for_timeout(900)
    pg7.click('.wr-go'); pg7.wait_for_timeout(1300)
    check('year: rewatch from Next cup', pg7.evaluate('WR.isOpen') and location_hash(pg7) == '#year')
    seen_again = "(() => { const c = document.querySelector('#wr .w-cur'); const t = c && c.querySelector('.w-intro .w-l > span'), b = c && c.querySelector('.w-body'); return !!t && !document.querySelector('#wr').classList.contains('w-paused') && getComputedStyle(b).opacity === '1' && ['none', 'matrix(1, 0, 0, 1, 0, 0)'].includes(getComputedStyle(t).transform); })()"
    pg7.wait_for_timeout(1600)
    check('year: rewatching shows everything again (not frozen from last time)', pg7.evaluate(seen_again))
    pg7.evaluate(f'WR.player.show({len(cards) - 1}, 1)'); pg7.wait_for_timeout(2400); pg7.click('#wr [data-w=replay]'); pg7.wait_for_timeout(3000)
    check('year: Watch again on the last card starts over, visible', pg7.evaluate('WR.player.i') == 0 and pg7.evaluate(seen_again))
    pg7.go_back(); pg7.wait_for_timeout(1300)
    check('year: back closes it', pg7.evaluate('WR.isOpen') is False and location_hash(pg7) != '#year', location_hash(pg7))
    check('year: no page errors', not errs7, '; '.join(errs7)); ctx7.close()
    # hide the bar, it stays hidden
    pg8, errs8, ctx8 = wr_page('2026-12-22T09:00:00+01:00', extra='')
    check('year: bar shows from 20 Dec for this year', 'Your 2026 in coffee' in pg8.inner_text('.wr-bar'))
    pg8.click('.wr-x'); pg8.wait_for_timeout(500)
    check('year: hide folds the bar away', pg8.locator('.wr-bar').count() == 0)
    pg8.reload(); pg8.wait_for_timeout(1000)
    check('year: hidden until the app is opened again', pg8.locator('.wr-bar').count() == 0 and pg8.evaluate("sessionStorage.getItem('drawdown-wrapped-hid')") == '2026' and 'hidden' not in (pg8.evaluate("localStorage.getItem('drawdown-wrapped')") or ''))
    pg8.evaluate("sessionStorage.removeItem('drawdown-wrapped-hid')"); pg8.reload(); pg8.wait_for_timeout(1000)
    check('year: back on a fresh open', pg8.locator('.wr-bar').count() == 1)
    check('year: no page errors (hide)', not errs8, '; '.join(errs8)); ctx8.close()
    # outside the window, too few cups, a year with thin data
    pg9, errs9, ctx9 = wr_page('2027-01-09T21:00:00+01:00')
    check('year: still there on 9 Jan', 'Your 2026 in coffee' in pg9.inner_text('.wr-bar')); ctx9.close()
    pg9, errs9, ctx9 = wr_page('2027-01-10T07:00:00+01:00')
    check('year: gone by itself on 10 Jan', pg9.locator('.wr-bar').count() == 0); ctx9.close()
    pg10, errs10, ctx10 = wr_page('2026-12-15T09:00:00+01:00')
    check('year: no bar before 20 Dec (the year isn’t done)', pg10.locator('.wr-bar').count() == 0); ctx10.close()
    pg11, errs11, ctx11 = wr_page('2027-01-05T09:00:00+01:00', seed=wr_seed([("2025-06-01T07:00:00Z", "sog", 15, 250, "4", 94, 180, 4, [], "ode", "")]))
    check('year: no bar without a cup that year', pg11.locator('.wr-bar').count() == 0); ctx11.close()
    TWO = [("2026-11-17T07:48:09Z","str",15,250,"21",94,140,4,["fruity","sour"],"c40",""), ("2026-11-18T06:06:35Z","sog",15,250,"4.1",93,182,5,["sweet","balanced"],"ode","Lovely")]
    pg14, errs14, ctx14 = wr_page('2027-01-01T18:00:00+01:00', seed=wr_seed(TWO))
    check('year: two cups get a bar too', '2 CUPS' in pg14.inner_text('.wr-bar').upper(), pg14.inner_text('#view')[:80])
    pg14.click('.wr-go'); pg14.wait_for_timeout(1400); two = pg14.evaluate('WR.player.ids')
    check('year: two cups, a short story', two == ['intro', 'cups', 'time', 'top', 'ext', 'words', 'flavour', 'team', 'mosaic', 'pass', 'outro'], ','.join(two))
    check('year: intro counts both', 'We counted both.' in pg14.inner_text('#wr .w-cur'))
    pg14.evaluate('WR.player.show(1, 1)'); pg14.wait_for_timeout(2600)
    check('year: rookie numbers', 'Rookie numbers.' in pg14.inner_text('#wr .w-cur') and 'A handful. Literally.' in pg14.inner_text('#wr .w-cur'), pg14.inner_text('#wr .w-cur')[:160])
    pg14.evaluate(f'WR.player.show({len(two) - 1}, 1)'); pg14.wait_for_timeout(2600)
    check('year: two cups, the end', '2 cups. 2 bags.' in pg14.inner_text('#wr .w-cur') and 'Log a few more cups' in pg14.inner_text('#wr .w-cur'), pg14.inner_text('#wr .w-cur')[:160])
    pg14.screenshot(path='/tmp/drawdown-year-two.png')
    check('year: no page errors (two cups)', not errs14, '; '.join(errs14)); ctx14.close()
    THIN = [("2026-03-02T07:10:00Z", None, 15, 250, "", None, None, 0, [], "ode", ""), ("2026-05-02T07:10:00Z", None, 15, 250, "", None, None, 0, [], "ode", ""),
            ("2026-06-02T19:10:00Z", None, 0, 0, "", None, None, 0, [], "ode", ""), ("2026-09-02T07:10:00Z", None, 15, 250, "", None, None, 0, [], "ode", ""), ("2026-10-02T07:10:00Z", None, 15, 250, "", None, None, 0, [], "ode", "")]
    pg12, errs12, ctx12 = wr_page('2027-01-02T09:00:00+01:00', seed=wr_seed(THIN, []))
    pg12.click('.wr-go'); pg12.wait_for_timeout(1400); thin = pg12.evaluate('WR.player.ids')
    check('year: thin year skips what it can’t show', thin == ['intro', 'cups', 'type', 'clock', 'mosaic', 'outro'], ','.join(thin))
    for n in range(len(thin)): pg12.evaluate(f'WR.player.show({n}, 1)'); pg12.wait_for_timeout(500)
    pg12.wait_for_timeout(1500)
    check('year: thin year plays to the end', 'Watch again' in pg12.inner_text('#wr .w-cur') and '5 cups.' in pg12.inner_text('#wr .w-cur') and 'bags' not in pg12.inner_text('#wr .w-cur h3'), pg12.inner_text('#wr .w-cur')[:80])
    check('year: no page errors (thin)', not errs12, '; '.join(errs12)); ctx12.close()
    # #year straight from a link, reduced motion
    pg13, errs13, ctx13 = wr_page('2027-01-03T09:00:00+01:00', motion='reduce')
    pg13.goto('about:blank'); pg13.goto(URL + '#year'); pg13.wait_for_timeout(1400)
    check('year: #year link opens it after loading', pg13.evaluate('WR.isOpen'))
    pg13.click('#wr [data-w=close]'); pg13.wait_for_timeout(600)
    check('year: close without history lands on Next cup', pg13.evaluate('WR.isOpen') is False and location_hash(pg13) == '#brew' and pg13.locator('.fl').count() == 1)
    check('year: no page errors (link)', not errs13, '; '.join(errs13)); ctx13.close()
    # 8. auto update (v1.34): a newer version loads by itself when you open the app, unless something's in progress
    newer = re.sub(r"const APP_VERSION = '[^']+'", "const APP_VERSION = '9.99 · test'", html, count=1)
    def upd_page(route_first):
        ctx = b.new_context(viewport={"width": 390, "height": 844}); pg = ctx.new_page(); errs = []; navs = []
        pg.on('pageerror', lambda e: errs.append(str(e))); pg.on('framenavigated', lambda f: f == pg.main_frame and navs.append(f.url))
        serve = lambda: pg.route(re.compile(r'.*/coffee/\?v=.*'), lambda r: r.fulfill(status=200, content_type='text/html; charset=utf-8', body=newer))
        if route_first: serve()
        pg.goto(URL); pg.wait_for_timeout(2500)
        return pg, errs, navs, ctx, serve
    pg15, errs15, navs15, ctx15, _ = upd_page(True)
    check('update: a newer version loads on opening', pg15.evaluate('APP_VERSION') == '9.99 · test' and 'v=9.99' in pg15.url, pg15.url)
    pg15.wait_for_timeout(1500)
    check('update: only once, no reload loop', len(navs15) == 2 and pg15.locator('.fl').count() == 1, str(navs15))
    check('update: no page errors', not errs15, '; '.join(errs15)); ctx15.close()
    pg16, errs16, navs16, ctx16, serve16 = upd_page(False)
    check('update: same version, nothing happens', len(navs16) == 1 and pg16.evaluate('APP_VERSION') != '9.99 · test')
    serve16(); pg16.evaluate("T.run = true; updAt = 0; document.dispatchEvent(new Event('visibilitychange'))"); pg16.wait_for_timeout(1500)
    check('update: waits while you brew', len(navs16) == 1)
    pg16.evaluate("T.run = false; taste.notes = 'half a thought'; updAt = 0; document.dispatchEvent(new Event('visibilitychange'))"); pg16.wait_for_timeout(1500)
    check('update: waits while you write tasting notes', len(navs16) == 1)
    pg16.evaluate("taste.notes = ''; updAt = 0; document.dispatchEvent(new Event('visibilitychange'))"); pg16.wait_for_timeout(2000)
    check('update: comes in when you come back to the app', pg16.evaluate('APP_VERSION') == '9.99 · test' and len(navs16) == 2, str(navs16))
    check('update: no page errors (coming back)', not errs16, '; '.join(errs16)); ctx16.close()
    b.close()
httpd.shutdown()
print('ALL PASS' if not fails else f'{len(fails)} FAILED: ' + ', '.join(fails))
sys.exit(1 if fails else 0)
