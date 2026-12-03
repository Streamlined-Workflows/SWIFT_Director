/* Stage Lab (prototype): one place built once as a 360° panorama, camera views cut from it, and the cast redrawn into a view.
   Runs inside index.html and uses its globals (P, PID, api, post, upload, view, toast, esc, openViewer, poll, currentView).
   The projection math lives here, in the page: placing the hero frame on the 2:1 panorama canvas, and cutting flat camera
   views back out of a panorama. A camera is three numbers: yaw (which way it faces; 0 is where the hero frame was), pitch
   (how far it tilts up), and fov (how wide the lens is, across the picture), all in degrees. */
(function () {
  const GREEN = [0, 255, 0];
  const VIEW = { w: 1344, h: 768 };                 // saved camera views: the size FLUX 3 Image Klein redraws at
  const rad = d => d * Math.PI / 180;
  const SL = { info: null, hero: '', heroImg: null, fov: 80, pano: '', panoData: null, cam: { yaw: 0, pitch: 0, fov: 75 }, view: '', actor: '', control: null };
  let built = false, root = null;

  /* ---------- the math ---------- */
  function pixels(src) {
    return new Promise((res, rej) => {
      const im = new Image(); im.crossOrigin = 'anonymous';
      im.onload = () => { const c = Object.assign(document.createElement('canvas'), { width: im.naturalWidth, height: im.naturalHeight }), x = c.getContext('2d');
        x.drawImage(im, 0, 0); res(x.getImageData(0, 0, c.width, c.height)); };
      im.onerror = () => rej(new Error('That picture could not be loaded.'));
      im.src = src;
    });
  }
  function sample(d, u, v, out, o, wrap) {          // bilinear; wraps left-right for a panorama
    const W = d.width, H = d.height, p = d.data;
    v = Math.max(0, Math.min(H - 1.001, v));
    if (wrap) u = ((u % W) + W) % W; else u = Math.max(0, Math.min(W - 1.001, u));
    const x0 = Math.floor(u), y0 = Math.floor(v), fx = u - x0, fy = v - y0, x1 = wrap ? (x0 + 1) % W : x0 + 1, y1 = y0 + 1;
    const a = (y0 * W + x0) * 4, b = (y0 * W + x1) * 4, c = (y1 * W + x0) * 4, e = (y1 * W + x1) * 4;
    for (let k = 0; k < 3; k++) out[o + k] = (p[a + k] * (1 - fx) + p[b + k] * fx) * (1 - fy) + (p[c + k] * (1 - fx) + p[e + k] * fx) * fy;
    out[o + 3] = 255;
  }
  /* The hero frame, seen by a camera facing yaw 0 / pitch 0 with a lens fov wide, placed on a W x H equirectangular canvas.
     Everything the hero frame does not cover is pure green, which the panorama LoRA fills. */
  function heroToPano(hero, fov, W, H) {
    const out = new ImageData(W, H), o = out.data, f = (hero.width / 2) / Math.tan(rad(fov) / 2), cx = hero.width / 2, cy = hero.height / 2;
    for (let j = 0; j < H; j++) {
      const lat = Math.PI / 2 - (j + 0.5) / H * Math.PI, cl = Math.cos(lat), y = Math.sin(lat);
      for (let i = 0; i < W; i++) {
        const lon = (i + 0.5) / W * 2 * Math.PI - Math.PI, x = cl * Math.sin(lon), z = cl * Math.cos(lon), at = (j * W + i) * 4;
        const u = z > 0 ? cx + f * x / z - 0.5 : -1, v = z > 0 ? cy - f * y / z - 0.5 : -1;
        if (z > 0 && u >= 0 && v >= 0 && u <= hero.width - 1 && v <= hero.height - 1) sample(hero, u, v, o, at, false);
        else { o[at] = GREEN[0]; o[at + 1] = GREEN[1]; o[at + 2] = GREEN[2]; o[at + 3] = 255; }
      }
    }
    return out;
  }
  /* A flat w x h camera view cut from a panorama. */
  function panoToView(pano, cam, w, h, into) {
    const out = into || new ImageData(w, h), o = out.data, f = (w / 2) / Math.tan(rad(cam.fov) / 2);
    const sp = Math.sin(rad(cam.pitch)), cp = Math.cos(rad(cam.pitch)), sy = Math.sin(rad(cam.yaw)), cy = Math.cos(rad(cam.yaw));
    const PW = pano.width, PH = pano.height;
    for (let j = 0; j < h; j++) {
      const ry = -(j + 0.5 - h / 2) / f, y1 = ry * cp + sp, z0 = -ry * sp + cp;
      for (let i = 0; i < w; i++) {
        const rx = (i + 0.5 - w / 2) / f, x2 = rx * cy + z0 * sy, z2 = -rx * sy + z0 * cy;
        const lon = Math.atan2(x2, z2), lat = Math.atan2(y1, Math.hypot(x2, z2));
        sample(pano, (lon / (2 * Math.PI) + 0.5) * PW - 0.5, (0.5 - lat / Math.PI) * PH - 0.5, o, (j * w + i) * 4, true);
      }
    }
    return out;
  }
  const toCanvas = (d, c) => { c = c || document.createElement('canvas'); c.width = d.width; c.height = d.height; c.getContext('2d').putImageData(d, 0, 0); return c; };
  window.StageLabMath = { heroToPano, panoToView, pixels };          // exposed for checking the math

  /* ---------- the page ---------- */
  const $s = sel => root.querySelector(sel);
  const entries = step => (P.generated || []).filter(g => g.kind === 'stage' && g.stage && g.stage.step === step).sort((a, b) => (b.created || 0) - (a.created || 0));
  const running = step => (P.image_jobs || []).filter(j => j.kind === 'stage' && j.stage && j.stage.step === step && j.status !== 'done');
  const remember = () => { try { localStorage.setItem('stagelab:' + PID, JSON.stringify({ hero: SL.hero, fov: SL.fov, pano: SL.pano, cam: SL.cam, view: SL.view, actor: SL.actor })); } catch (e) { /* storage off */ } };
  const recall = () => { try { Object.assign(SL, JSON.parse(localStorage.getItem('stagelab:' + PID) || '{}')); } catch (e) { /* storage off */ } };
  const why = step => { const r = SL.info && SL.info.ready[step]; return !r ? 'Asking the server what it can run…' : r.ready ? '' : r.why; };

  function build() {
    root = document.getElementById('v-stagelab');
    root.innerHTML = `<section class="sl">
      <h2>Stage Lab <span class="pill">prototype</span></h2>
      <p class="hint">Builds a place once, as a 360° panorama, so every shot there is cut from the same room. 1: one picture of the place, empty.
        2: the panorama painted around it. 3: look around and save camera views; two views facing different ways are the begin and end of a pan.
        4: redraw a view with an actor in it. Everything made here also goes to the Library.</p>
      <div class="sl-step"><h3>1. Hero frame</h3>
        <div class="sl-cols"><div>
          <label for="slPlace">The place (empty: nobody in it)</label><textarea id="slPlace" rows="4"></textarea>
          <label for="slStyle">Visual style</label><input id="slStyle" type="text">
          <div class="row" style="margin-top:8px"><button type="button" class="primary" id="slHeroGo">Generate hero frame</button>
            <span class="addsrc"><button type="button" class="small" id="slHeroUp">Upload</button><button type="button" class="small" id="slHeroLib">Apply from Library</button></span>
            <input type="file" id="slHeroFile" accept="image/*" hidden></div>
          <div class="hint" id="slHeroWhy"></div>
        </div><div>
          <div class="sl-pic" id="slHeroPic"><span class="hint">No hero frame yet.</span></div>
          <label for="slFov">Hero frame's lens width: <b id="slFovVal"></b></label><input type="range" id="slFov" min="40" max="110" step="1">
          <div class="hint">How much of the room the hero frame shows across. About 80° suits a wide shot. If the panorama looks stretched or squashed around the hero frame, change this and make the panorama again.</div>
        </div></div>
        <div class="sl-grid" id="slHeroes"></div>
      </div>
      <div class="sl-step"><h3>2. 360° panorama</h3>
        <div class="row"><button type="button" class="primary" id="slPanoGo">Make the 360° panorama</button><span class="hint" id="slPanoWhy"></span></div>
        <div class="sl-control"><canvas id="slControl" width="512" height="256"></canvas><span class="hint">What the panorama model is given: the hero frame placed in the room, green where it paints. 20 steps at 2048 x 1024.</span></div>
        <div class="sl-grid wide" id="slPanos"></div>
      </div>
      <div class="sl-step"><h3>3. Look around and save camera views</h3>
        <div class="sl-look"><canvas id="slLook" width="768" height="439" title="Drag to look around. Scroll to zoom."></canvas>
          <div class="row" style="margin-top:8px"><span id="slCamText" class="hint"></span><span class="spacer"></span>
            <button type="button" class="small" id="slCamHero" title="Face where the hero frame was">Face the hero frame</button>
            <button type="button" class="primary" id="slViewGo">Save this camera view</button></div></div>
        <div class="sl-grid" id="slViews"></div>
      </div>
      <div class="sl-step"><h3>4. Redraw a view with an actor</h3>
        <div class="sl-cols"><div>
          <label for="slActor">Actor</label><select id="slActor"></select>
          <label for="slAction">What they are doing</label><textarea id="slAction" rows="3" placeholder="For example: she sits in the left pilot seat, gripping the controls and looking out of the cracked window"></textarea>
          <div class="row" style="margin-top:8px"><button type="button" class="primary" id="slShotGo">Redraw with the actor</button></div>
          <div class="hint" id="slShotWhy"></div>
        </div><div><div class="sl-pic" id="slViewPic"><span class="hint">Pick a saved camera view (Use for a shot).</span></div></div></div>
        <div class="sl-grid" id="slShots"></div>
      </div></section>`;
    $s('#slHeroGo').onclick = () => go($s('#slHeroGo'), async () => { await post('/api/stage/hero', { project: PID, place: $s('#slPlace').value, style: $s('#slStyle').value }); });
    $s('#slHeroUp').onclick = () => $s('#slHeroFile').click();
    $s('#slHeroFile').onchange = async ev => { const f = ev.target.files[0]; ev.target.value = ''; if (!f) return; try { setHero(await upload(f)); } catch (e) { toast(e.message); } };
    $s('#slHeroLib').onclick = () => { if (!window.AssetGenerator) return toast('The library could not be opened. Reload the page.');
      AssetGenerator.pickFromLibrary({ pid: PID, view }, image => setHero(image), SL.hero ? [SL.hero] : []); };
    $s('#slFov').oninput = () => { SL.fov = +$s('#slFov').value; $s('#slFovVal').textContent = SL.fov + '°'; drawControl(); remember(); };
    $s('#slPanoGo').onclick = () => go($s('#slPanoGo'), async () => {
      const control = await controlPicture();
      await post('/api/stage/pano', { project: PID, hero: SL.hero, fov: SL.fov, place: $s('#slPlace').value, style: $s('#slStyle').value, control });
    });
    const look = $s('#slLook');
    look.onpointerdown = ev => { if (!SL.panoData) return; look.setPointerCapture(ev.pointerId); const from = { x: ev.clientX, y: ev.clientY, yaw: SL.cam.yaw, pitch: SL.cam.pitch };
      look.onpointermove = e => { const k = SL.cam.fov / look.clientWidth; SL.cam.yaw = wrapYaw(from.yaw - (e.clientX - from.x) * k); SL.cam.pitch = Math.max(-85, Math.min(85, from.pitch + (e.clientY - from.y) * k)); drawLook(); };
      look.onpointerup = look.onpointercancel = () => { look.onpointermove = null; remember(); }; };
    look.addEventListener('wheel', ev => { if (!SL.panoData) return; ev.preventDefault(); SL.cam.fov = Math.max(30, Math.min(110, SL.cam.fov * Math.exp(ev.deltaY * 0.001))); drawLook(); remember(); }, { passive: false });
    $s('#slCamHero').onclick = () => { SL.cam = { yaw: 0, pitch: 0, fov: SL.fov }; drawLook(); remember(); };
    $s('#slViewGo').onclick = () => go($s('#slViewGo'), async () => {
      if (!SL.panoData) throw new Error('Choose a panorama to look around first.');
      const c = toCanvas(panoToView(SL.panoData, SL.cam, VIEW.w, VIEW.h));
      const r = await post('/api/stage/view', { project: PID, pano: SL.pano, image: c.toDataURL('image/png'), ...SL.cam });
      P.generated = r.generated; SL.view = r.entry.image; remember(); render();
    });
    $s('#slActor').onchange = () => { SL.actor = $s('#slActor').value; remember(); render(); };
    $s('#slShotGo').onclick = () => go($s('#slShotGo'), async () => {
      const a = P.actors.find(x => x.id === SL.actor); if (!a) throw new Error('Choose an actor first.');
      if (!SL.view) throw new Error('Pick a saved camera view first (Use for a shot).');
      const ticked = typeof refsOf === 'function' ? [...refsOf(a)] : [];
      const cast = (ticked.length ? ticked : a.views.map(v => v.image)).slice(0, (SL.info || {}).max_cast || 3);
      await post('/api/stage/shot', { project: PID, view: SL.view, cast, width: VIEW.w, height: VIEW.h, who: a.name || 'the character', action: $s('#slAction').value, style: $s('#slStyle').value });
    });
    built = true;
  }
  const wrapYaw = y => ((y + 180) % 360 + 360) % 360 - 180;
  async function go(btn, fn) {
    const was = btn.textContent; btn.disabled = true; btn.textContent = 'Working…';
    try { await fn(); await poll(true); render(); } catch (e) { toast(e.message); }
    btn.disabled = false; btn.textContent = was; render();
  }
  async function setHero(image) {
    SL.hero = image; SL.heroImg = null; remember(); render();
    try { SL.heroImg = await pixels(view(image)); } catch (e) { toast(e.message); }
    drawControl(); render();
  }
  function drawControl() {
    const c = $s('#slControl'), x = c.getContext('2d');
    if (!SL.heroImg) { x.fillStyle = '#00ff00'; x.fillRect(0, 0, c.width, c.height); return; }
    toCanvas(heroToPano(SL.heroImg, SL.fov, c.width, c.height), c);
  }
  async function controlPicture() {
    if (!SL.hero) throw new Error('Choose a hero frame first.');
    if (!SL.heroImg) SL.heroImg = await pixels(view(SL.hero));
    const [W, H] = (SL.info && SL.info.pano_size) || [2048, 1024];
    SL.control = toCanvas(heroToPano(SL.heroImg, SL.fov, W, H));
    return SL.control.toDataURL('image/png');
  }
  async function setPano(image) {
    SL.pano = image; SL.panoData = null; remember(); render();
    try { SL.panoData = await pixels(view(image)); } catch (e) { toast(e.message); }
    drawLook(); render();                       // the camera buttons wait for the panorama's pixels
  }
  let lookFrame = 0;
  function drawLook() {
    cancelAnimationFrame(lookFrame);
    lookFrame = requestAnimationFrame(() => {
      const c = $s('#slLook'), x = c.getContext('2d');
      $s('#slCamText').textContent = SL.panoData ? `Facing ${Math.round(SL.cam.yaw)}°, tilt ${Math.round(SL.cam.pitch)}°, lens ${Math.round(SL.cam.fov)}°. Drag to look around, scroll to zoom.` : '';
      if (!SL.panoData) { x.fillStyle = '#111'; x.fillRect(0, 0, c.width, c.height); x.fillStyle = '#888'; x.font = '14px sans-serif'; x.fillText('Choose a panorama (Look around) to see it here.', 20, 30); return; }
      x.putImageData(panoToView(SL.panoData, SL.cam, c.width, c.height), 0, 0);
    });
  }
  function card(g, actions) {
    const d = document.createElement('div'); d.className = 'sl-card' + (actions.on ? ' on' : '');
    d.innerHTML = `<img alt="" src="${view(g.image)}"><div class="hint">${esc(g.label || '')} · ${when(g.created)}</div><div class="row"></div>`;
    d.querySelector('img').onclick = () => openViewer(view(g.image), g.label || 'Stage Lab');
    (actions.buttons || []).forEach(([text, fn, primary]) => { const b = document.createElement('button'); b.type = 'button'; b.className = 'small' + (primary ? ' primary' : ''); b.textContent = text; b.onclick = fn; d.querySelector('.row').append(b); });
    return d;
  }
  function waiting(j) {
    const d = document.createElement('div'); d.className = 'sl-card';
    d.innerHTML = j.status === 'error' ? `<div class="wait err">${esc(j.error || 'Failed')}</div><div class="row"><span class="hint">${esc(j.label || '')}</span><span class="spacer"></span><button type="button" class="ghost small" title="Clear">✕</button></div>`
      : `<div class="wait"><div>${j.status === 'running' ? 'Working on the server…' : 'Waiting in the queue…'}</div><div class="pbar"><i id="pb-${j.id}"></i></div><div id="pt-${j.id}" class="hint"></div></div><div class="hint">${esc(j.label || '')}</div>`;
    const del = d.querySelector('button');
    if (del) del.onclick = async () => { try { await post('/api/image_jobs/clear', { project: PID, ids: [j.id] }); P.image_jobs = P.image_jobs.filter(x => x !== j); render(); } catch (e) { toast(e.message); } };
    return d;
  }
  function list(el, step, make) {
    el.innerHTML = '';
    running(step).forEach(j => el.append(waiting(j)));
    entries(step).forEach(g => el.append(make(g)));
    if (!el.children.length) el.innerHTML = '<span class="hint">Nothing yet.</span>';
  }
  function render() {
    if (!built || currentView !== 'stagelab') return;
    const pic = (el, image, empty) => { el.innerHTML = image ? `<img alt="" src="${view(image)}">` : `<span class="hint">${empty}</span>`; const i = el.querySelector('img'); if (i) i.onclick = () => openViewer(view(image), 'Stage Lab'); };
    pic($s('#slHeroPic'), SL.hero, 'No hero frame yet.');
    $s('#slFov').value = SL.fov; $s('#slFovVal').textContent = SL.fov + '°';
    $s('#slHeroWhy').textContent = why('hero'); $s('#slHeroGo').disabled = !!why('hero');
    list($s('#slHeroes'), 'hero', g => card(g, { on: g.image === SL.hero, buttons: [[g.image === SL.hero ? 'Hero frame' : 'Use as hero frame', () => setHero(g.image), g.image !== SL.hero]] }));
    const panoWhy = why('pano') || (SL.hero ? '' : 'Choose a hero frame first.');
    $s('#slPanoWhy').textContent = panoWhy; $s('#slPanoGo').disabled = !!panoWhy;
    list($s('#slPanos'), 'pano', g => card(g, { on: g.image === SL.pano, buttons: [[g.image === SL.pano ? 'Looking around' : 'Look around', () => setPano(g.image), g.image !== SL.pano]] }));
    $s('#slViewGo').disabled = !SL.panoData; $s('#slCamHero').disabled = !SL.panoData;
    list($s('#slViews'), 'view', g => card(g, { on: g.image === SL.view, buttons: [[g.image === SL.view ? 'Chosen for a shot' : 'Use for a shot', () => { SL.view = g.image; remember(); render(); }, g.image !== SL.view],
      ['Look here', () => { if (g.source !== SL.pano) setPano(g.source); SL.cam = { yaw: g.stage.yaw, pitch: g.stage.pitch, fov: g.stage.fov }; drawLook(); remember(); }]] }));
    const actors = P.actors.filter(a => a.views.length);
    if (!actors.some(a => a.id === SL.actor)) SL.actor = (actors.find(a => /misty/i.test(a.name || '')) || actors[0] || {}).id || '';
    $s('#slActor').innerHTML = actors.length ? actors.map(a => `<option value="${esc(a.id)}">${esc(a.name || 'Actor')} (${a.views.length} picture${a.views.length === 1 ? '' : 's'})</option>`).join('') : '<option value="">No actors with pictures yet (Assets)</option>';
    $s('#slActor').value = SL.actor;
    pic($s('#slViewPic'), SL.view, 'Pick a saved camera view (Use for a shot).');
    const shotWhy = why('shot') || (!SL.view ? 'Pick a saved camera view first.' : !SL.actor ? 'Add an actor with pictures in Assets first.' : '');
    $s('#slShotWhy').textContent = shotWhy; $s('#slShotGo').disabled = !!shotWhy;
    list($s('#slShots'), 'shot', g => card(g, {}));
    if (typeof paintProgress === 'function') paintProgress();
  }
  async function show() {
    if (!built) build();
    if (SL.pid !== PID) { Object.assign(SL, { hero: '', heroImg: null, pano: '', panoData: null, view: '', actor: '' }); recall(); SL.pid = PID; }
    render();
    try { SL.info = await api('/api/stage/info'); } catch (e) { toast(e.message); }
    if (SL.info && !$s('#slPlace').value.trim()) $s('#slPlace').value = SL.info.place;
    if (SL.info && !$s('#slStyle').value.trim()) $s('#slStyle').value = ((P.assist || {}).story || {}).style || SL.info.style;
    if (SL.hero && !SL.heroImg) pixels(view(SL.hero)).then(d => { SL.heroImg = d; drawControl(); }).catch(() => {}); else drawControl();
    if (SL.pano && !SL.panoData) setPano(SL.pano); else drawLook();
    render();
  }
  window.StageLab = { show, render };
})();
