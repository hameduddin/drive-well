
// Runs the web page's own script against a tiny fake DOM and saved API answers, and prints what it shows.
// Usage: node page_check.js index.html answer.json...   (used by test_drivewell.py when node is installed)
const fs = require('fs');
const errors = process.argv[2] === '--problems', withMap = process.argv[2] === '--map', ordering = process.argv[2] === '--order', whole = process.argv[2] === '--files';
const [page, ...answers] = process.argv.slice(process.argv[2].startsWith('--') ? 3 : 2);
const html = fs.readFileSync(page, 'utf8'), script = html.split('<script>')[1].split('</script>')[0];
const asDom = k => k instanceof Node ? k : String(k);   // what a browser does with anything that isn't a node
class Node { constructor(tag){ this.tag = tag; this.children = []; this.value = ''; this.checked = false; this.dataset = {}; this.className = ''; this.style = {}; this.on = {}; this.attrs = {}; this.selectedOptions = [{text: 'v'}]; this.textContent = '';
    this.classList = {
      add: (...cs) => { const s = new Set(String(this.className).split(' ').filter(Boolean)); for (const c of cs) s.add(c); this.className = [...s].join(' '); },
      remove: (...cs) => { const s = new Set(String(this.className).split(' ').filter(Boolean)); for (const c of cs) s.delete(c); this.className = [...s].join(' '); },
      contains: c => String(this.className).split(' ').includes(c),
      toggle: (c, on) => { const has = this.classList.contains(c), want = on === undefined ? !has : Boolean(on); if (want) this.classList.add(c); else this.classList.remove(c); return want; },
    }; }
  get textContent(){ return this.own; } set textContent(t){ this.own = t; this.children = []; }
  took(k){ return k.map(asDom).map(n => { if (n instanceof Node) n.parent = this; return n; }); }
  append(...k){ this.children.push(...this.took(k)); } replaceChildren(...k){ this.children = this.took(k); } removeAttribute(k){ delete this.attrs[k]; }
  after(n){ const all = this.parent.children, i = all.indexOf(this); all.splice(i < 0 ? all.length : i + 1, 0, n); n.parent = this.parent; }
  contains(target){ for (let n = target; n; n = n.parent) if (n === this) return true; return false; }
  get isConnected(){ for (let n = this; n; n = n.parent) { if (n._static) return true; if (!n.parent || !n.parent.children.includes(n)) return false; } return false; }
  closest(q){ const is = n => q === '[hidden]' ? n.hidden : q[0] === '.' ? String(n.className).split(' ').includes(q.slice(1)) : n.tag === q; for (let n = this; n; n = n.parent) if (is(n)) return n; return null; } insertBefore(n, before){ n.remove(); const i = this.children.indexOf(before); this.children.splice(i < 0 ? this.children.length : i, 0, n); n.parent = this; } remove(){ this._static = false; if (this.parent) this.parent.children = this.parent.children.filter(c => c !== this); } scrollIntoView(){}
  addEventListener(type, f){ (this.on[type] ||= []).push(f); } removeEventListener(type, f){ if (this.on[type]) this.on[type] = this.on[type].filter(fn => fn !== f); } setAttribute(k, v){ this.attrs[k] = v; if (k.startsWith('data-')) this.dataset[k.slice(5).replace(/-([a-z])/g, (_, c) => c.toUpperCase())] = String(v); } getAttribute(k){ return this.attrs[k] ?? null; } get options(){ return this.children; } get parentElement(){ return this.parent || (this.box ||= new Node('div')); }
  fire(type, e = {}){ e = { target: this, preventDefault(){ this.defaultPrevented = true; }, stopPropagation(){ this.propagationStopped = true; }, ...e };
    for (const l of [...(docListeners[type] || [])].filter(l => l.capture)) { l.f(e); if (e.propagationStopped) return e; }
    for (const f of [...(this.on[type] || []), this['on' + type]]) if (f) f(e);
    if (!e.propagationStopped && ['input', 'change'].includes(type)) for (let n = this.parent; n; n = n.parent) { for (const f of n.on[type] || []) f(e); if (e.propagationStopped) break; }
    if (!e.propagationStopped && type === 'click') for (const l of [...(docListeners[type] || [])].filter(l => !l.capture)) { l.f(e); if (e.propagationStopped) break; }
    return e; }
  keyIn(text){ this.value = text; this.fire('input'); } focus(){ document.focused = this; } querySelector(){ return this.children[0] || new Node('x'); } querySelectorAll(){ return this.children.flatMap(c => c.children ? [c, ...c.querySelectorAll()] : []).filter(n => ['input','select'].includes(n.tag)); }
  text(){ return (this.textContent || '') + this.children.map(c => c instanceof Node ? c.text() : c).join('') + (['dd','tr','li','div','h3'].includes(this.tag) ? '\n' : ['dt','td','th'].includes(this.tag) ? ' | ' : ''); } }
const ids = {}, domNodes = []; for (const m of html.matchAll(/<(\w+)[^>]*\bid="([^"]+)"/g)) ids[m[2]] = new Node(m[1]);
{ let at = null;      // which element is inside which, from the page's HTML
  for (const m of html.split('<body>')[1].split('<script>')[0].matchAll(/<(\/?)(\w+)([^>]*)>/g)) { if (m[1]) { at = at && at.parent; continue; }
    const id = /\bid="([^"]+)"/.exec(m[3]), node = id ? ids[id[1]] : new Node(m[2]); node._static = true; node.parent = at; node.className = (/class="([^"]+)"/.exec(m[3]) || ['', ''])[1]; if (/\stype="?(\w+)/.test(m[3])) node.type = /\stype="?(\w+)/.exec(m[3])[1];
    if (/\bhidden\b/.test(m[3])) node.hidden = true;
    for (const dm of m[3].matchAll(/\b(data-[a-z-]+)="([^"]*)"/g)) node.setAttribute(dm[1], dm[2]);
    domNodes.push(node);
    if (!['input', 'br', 'img'].includes(m[2])) at = node; } }
const walk = n => [n, ...n.children.filter(c => c instanceof Node).flatMap(walk)];
const allNodes = () => { const seen = new Set(), add = n => { if (!n || !(n instanceof Node) || seen.has(n)) return; seen.add(n); for (const c of n.children) add(c); }; for (const n of domNodes) add(n); return [...seen]; };
let carMode = 'preset';
const docListeners = {};
const document = { getElementById: id => { const made = walk(ids.result).find(n => n.id === id) || (ids.explore && walk(ids.explore).find(n => n.id === id)) || (ids.labControls && walk(ids.labControls).find(n => n.id === id)) || (ids.labOutput && walk(ids.labOutput).find(n => n.id === id)) || (ids.labTabs && walk(ids.labTabs).find(n => n.id === id)) || (ids.roadtrips && walk(ids.roadtrips).find(n => n.id === id)) || (ids.rtRegions && walk(ids.rtRegions).find(n => n.id === id)) || (ids.rtModes && walk(ids.rtModes).find(n => n.id === id)) || (ids.rtSeasons && walk(ids.rtSeasons).find(n => n.id === id)) || (ids.rtList && walk(ids.rtList).find(n => n.id === id)) || (ids.rtDetailBody && walk(ids.rtDetailBody).find(n => n.id === id)) || (ids.routeStates && walk(ids.routeStates).find(n => n.id === id)) || (ids.demoStrip && walk(ids.demoStrip).find(n => n.id === id)); if (made) return made; if (id.includes('-')) return null; if (!ids[id]) throw new Error('no element #' + id); return ids[id]; }, createElement: t => new Node(t), createElementNS: (_, t) => new Node(t),
  querySelector: q => { const v = /value="(\w+)"/.exec(q); return { value: carMode, get checked(){ return true; }, set checked(on){ if (v) carMode = v[1]; } }; },
  querySelectorAll: q => q === '[data-mode]' ? allNodes().filter(n => 'data-mode' in n.attrs) : q === '#form [data-mode]' ? allNodes().filter(n => 'data-mode' in n.attrs && ids.form && ids.form.contains(n)) : [],
  body: Object.assign(new Node('body'), { _static: true }),
  on: {},
  addEventListener(type, f, opts){ const capture = Boolean(typeof opts === 'boolean' ? opts : opts && opts.capture); (docListeners[type] ||= []).push({ f, capture }); this.on[type] = e => { const ev = { preventDefault(){ this.defaultPrevented = true; }, stopPropagation(){ this.propagationStopped = true; }, ...(e || {}) }; for (const l of [...(docListeners[type] || [])]) { l.f(ev); if (ev.propagationStopped) break; } return ev; }; },
  removeEventListener(type, f, opts){ if (!docListeners[type]) return; const capture = opts === undefined ? null : Boolean(typeof opts === 'boolean' ? opts : opts && opts.capture); docListeners[type] = f ? docListeners[type].filter(l => l.f !== f || (capture !== null && l.capture !== capture)) : []; if (!docListeners[type].length) delete this.on[type]; } };
document.head = Object.assign(new Node('head'), { _static: true });
document.documentElement = Object.assign(new Node('html'), { _static: true });
const bodies = [], asked = [];
const CARS = { '/api/money': { version: 3, public: false, provider: 'osm', turnstile_sitekey: '', theme: '', parent_url: '', parent_name: '', currencies: ['CAD', 'EUR', 'USD'], countries: [{ code: 'CA', currency: 'CAD', unit: 'L', regions: ['BC', 'ON'] }, { code: 'DE', currency: 'EUR', unit: 'L', regions: [] }, { code: 'JP', currency: 'JPY', unit: 'L', regions: [] }, { code: 'US', currency: 'USD', unit: 'gal', regions: ['CA', 'CO', 'MA', 'UT'] }], region_names: { US: { CA: 'California', CO: 'Colorado', MA: 'Massachusetts', UT: 'Utah' }, CA: { BC: 'British Columbia', ON: 'Ontario' } } }, '/api/countries': ['DE', 'US'], '/api/map': { tiles: 'https://tile.openstreetmap.org/{z}/{x}/{y}.png', credit: '' }, '/api/years': ['2026', '2020'], '/api/makes': ['BMW', 'Honda'], '/api/models': ['330i', 'Civic 4Dr'], '/api/options': [{ text: 'Auto', value: '100' }, { text: 'Manual', value: '101' }],
  '/api/presets': [{ id: 'camper-van', label: 'Camper van', mpg: 16, kind: 'fuel', tank_l: 95, two_wheeler: false, motorway_ok: true },
    { id: 'scooter-50', label: 'Moped / 50 cc scooter (no motorways)', mpg: 102, kind: 'fuel', tank_l: 5, two_wheeler: true, motorway_ok: false },
    { id: 'motorcycle-commuter', label: 'Motorcycle, commuter / middleweight (300-500 cc)', mpg: 62, kind: 'fuel', tank_l: 14, two_wheeler: true, motorway_ok: true },
    { id: 'e-scooter', label: 'Electric scooter / moped (urban, no motorways)', mpg: 0, kind: 'electric', fuel: 'electricity', kwh_per_100km: 5, tank_l: 3.5, two_wheeler: true, motorway_ok: false, charge_kw: 1.5 },
    { id: 'e-motorcycle', label: 'Electric motorcycle (highway-capable)', mpg: 0, kind: 'electric', fuel: 'electricity', kwh_per_100km: 9, tank_l: 14, two_wheeler: true, motorway_ok: true, charge_kw: 6.6 },
    { id: 'bicycle', label: 'Bicycle (human-powered, carb-fueled)', kind: 'bicycle', kcal_per_km: 22, cruise_kmh: 21 }],
  '/api/cars': [{ year: '2020', make: 'Honda', model: 'Civic 4Dr', first: '2016', last: '2026', year_given: true }, { year: '2026', make: 'BMW', model: '330i', first: '2001', last: '2026', year_given: false }] };
const run = new Function('document', 'window', 'fetch', 'Option', 'Node', 'localStorage', 'navigator', script + '; return { estimate, render, renderCompare, drawMap, showTemp, showLoad, loadOptions, commuteState, cmWeekendBounds, stops, prefs, cars, compareCars, readFile, saveTrip, saveResult, askPrice, powerOf, stateFrom, fieldOf, report, setPlace, showCar, showMode, setCar, usualUnit, useOrder, orderResult, apply, loadDemo, loadRoadTrip, openInfo, closeInfo, positionInfoPop, setView, importMapUrl, safeUrl, renderLabOutput, renderRoadTripDetail, fetchRoadTrips, applyPublicConfig, syncThemeToggle, syncFullscreenButton, allowedParentOrigin, targetParentOrigin, setFullscreenUi, ensureTurnstileToken, get fullscreenActive(){ return fullscreenActive; }, resetExplain: () => { explainTopics = {}; }, setExplain: t => { explainTopics = t; }, get activeView(){ return activeView; }, get compared(){ return compared; }, get last(){ return last; }, set last(v){ last = v; }, get planned(){ return planned; }, get ownPrices(){ return ownPrices; }, priceOptions, get extra(){ return extra; }, get stale(){ return stale; }, get keepPlan(){ return keepPlan; }, set keepPlan(v){ keepPlan = v; }, get edits(){ return edits; }, get infoOpen(){ return infoOpen; }, get activeDemo(){ return activeDemo; }, get turnstileToken(){ return turnstileToken; }, get turnstileErrorCode(){ return turnstileErrorCode; }, get turnstileWidgetId(){ return turnstileWidgetId; } };');
// A stand-in for Leaflet that remembers what was put on the map.
const L = {}, onMap = { pins: [], lines: [], popup: null, click: null }, onRtMap = { pins: [], lines: [], fit: null };
let credits = '', tileUrl = '', groups = 0, rtGroups = 0;
L.map = container => {
  const isRt = container === ids.rtMap;
  return { _isRt: isRt, attributionControl: { addAttribution(t){ credits += t; } }, setView(){ return this; }, on(_, f){ if (!isRt) onMap.click = f; }, getZoom: () => 3, invalidateSize(){}, fitBounds(b){ (isRt ? onRtMap : onMap).fit = b; }, closePopup(){ onMap.popup = null; } };
};
L.tileLayer = (url, o) => (tileUrl = url + o.referrerPolicy, { addTo(){} });
L.layerGroup = () => {
  let list = [];
  return {
    addTo(m){ list = m && m._isRt ? (rtGroups++ ? onRtMap.pins : onRtMap.lines) : (groups++ ? onMap.pins : onMap.lines); return this; },
    clearLayers(){ list.length = 0; },
    get list(){ return list; },
  };
};
L.divIcon = o => o;
L.marker = (at, o) => ({ at, o, addTo(g){ g.list.push(this); return this; }, on(_, f){ this.drop = f; }, getLatLng(){ return point(...this.at); } });
L.polyline = pts => ({ pts, addTo(g){ g.list.push(this); return this; }, getBounds: () => pts });
L.circleMarker = at => ({ at, addTo(g){ g.list.push(this); return this; }, on(_, f){ this.click = f; return this; }, bindTooltip(t){ if (!(t instanceof Node)) throw new Error('tooltip given as HTML text'); return this; } });
L.popup = () => ({ setLatLng(){ return this; }, setContent(c){ this.c = c; return this; }, openOn(){ onMap.popup = this.c; } });
const point = (lat, lng) => ({ lat, lng, wrap(){ return this; } });
const queue = answers.map(a => JSON.parse(fs.readFileSync(a)));
let failNext = false, hang = false, release = null;      // hang: true until cancelled, 'wait' until released
// what the server sends for an estimate: progress, then the result, arriving in pieces
const streamed = (r, signal) => { const bytes = new TextEncoder().encode(JSON.stringify({ progress: "Reading the roads' details, 1 of 2" }) + '\n' + JSON.stringify({ result: r }) + '\n'), parts = [bytes.slice(0, 15), bytes.slice(15, 90), bytes.slice(90)];
  return { ok: true, status: 200, body: { getReader: () => ({ read: async () => hang === 'wait' && parts.length === 1 ? new Promise(ok => { release = () => ok({ done: false, value: parts.shift() }); }) : hang && parts.length === 1 ? new Promise((_, no) => signal.addEventListener('abort', () => no(new Error('aborted')))) : parts.length ? { done: false, value: parts.shift() } : { done: true } }) } }; };
const answer = signal => { if (failNext) { const e = failNext === true ? { error: 'no such luck' } : failNext; failNext = false; return { ok: false, status: 400, json: async () => e }; }
  if (errors || whole) return streamed(JSON.parse(JSON.stringify(queue[0])), signal);
  const r = queue.length > 1 || !withMap ? queue.shift() : JSON.parse(JSON.stringify(queue[0]));
  if (withMap) { const asked = bodies.at(-1); if (!asked.stations) r.stations = null; const at = t => /^-?[\d.]+,-?[\d.]+$/.test(t) ? t.split(',').map(Number) : [40, -70]; r.stops = asked.stops.map(t => ({ ...r.stops[0], lat: at(t)[0], lon: at(t)[1] }));
    r.fills = r.fills.filter(f => f.yours == null).concat(asked.fill.map((t, i) => ({ ...r.fills[0], yours: i, suggested: false, station: t.split('=')[0], charger_kw_source: t.includes(';') ? 'yours' : 'map' }))); }
  return streamed(r, signal); };
let offline = process.argv[2] === '--offline';
let busy = false, orderBody = null, compareBody = null, sentFile = null, exported = null, exportedResult = null, opened = null, importError = null, exploredBody = null, exploreError = null, explainHold = null, rtHold = null, rtDetailHold = null, rtExtraTrips = [];
const FAKE_ROADTRIP_SOURCES = {
  'rt-fhwa-big-sur': { id: 'rt-fhwa-big-sur', title: 'FHWA National Scenic Byways: Big Sur Coast Highway', url: 'https://fhwaapps.fhwa.dot.gov/bywaysp', note: 'All-American Road designation' },
  'rt-oman-tourism': { id: 'rt-oman-tourism', title: 'Oman Ministry of Heritage & Tourism', url: 'https://experienceoman.om/', note: 'Hajar Mountain scenic route' },
  'rt-no-atlantic': { id: 'rt-no-atlantic', title: 'Norwegian Scenic Routes: Atlanterhavsvegen', url: 'https://www.nasjonaleturistveger.no/', note: 'Official Norwegian Scenic Route' },
  'rt-bike-shimanami': { id: 'rt-bike-shimanami', title: 'Japan National Cycle Routes: Shimanami Kaido', url: 'https://www.mlit.go.jp/road/bicycleuse/good-cycle-japan/national_cycle_route/', note: 'Official National Cycle Route' },
};
const FAKE_ROADTRIPS = [
  { id: 'us-pacific-coast-highway', title: 'Pacific Coast Highway (Big Sur)', mode: 'driving', region: 'north-america', countries: ['US'],
    stops: [{ place: 'Monterey, CA', at: '36.6002,-121.8947' }, { place: 'Big Sur, CA', at: '36.2704,-121.8081' }, { place: 'Morro Bay, CA', at: '35.3658,-120.8499' }],
    round_trip: false, distance_km: 237, days: [1, 2], best_seasons: ['spring', 'autumn'], suggested_month: 5,
    seasonal_notes: 'Check Caltrans for Highway 1 rockslide closures.', themes: ['coastal', 'forest'], ev_readiness: 'high',
    rating: 5.0, designation: 'FHWA All-American Road', summary: 'Clifftop redwoods, Bixby Creek Bridge, and Pacific surf.',
    photo_query: 'Pacific Coast Highway Big Sur',
    special_links: [{ label: 'Caltrans QuickMap', url: 'https://quickmap.dot.ca.gov/' }],
    source_ref: ['rt-fhwa-big-sur'], default_prices: null },
  { id: 'om-jebel-akhdar-loop', title: 'Dubai to Muscat & Jebel Akhdar', mode: 'driving', region: 'middle-east', countries: ['AE', 'OM'],
    stops: [{ place: 'Dubai, UAE', at: '25.2048,55.2708' }, { place: 'Nizwa, Oman', at: '22.9333,57.5333' }, { place: 'Muscat, Oman', at: '23.5880,58.3829' }],
    round_trip: true, distance_km: 890, days: [3, 5], best_seasons: ['winter', 'autumn'], suggested_month: 2,
    seasonal_notes: 'Best Nov–Mar when desert highs stay mild; 4WD needed for Saiq Plateau.', themes: ['desert', 'mountain'], ev_readiness: 'sparse',
    rating: 4.5, designation: 'Oman Ministry of Heritage & Tourism Route', summary: 'Hajar Mountain canyons, forts, and Arabian Sea cliffs.',
    photo_query: 'Jebel Akhdar Oman',
    source_ref: ['rt-oman-tourism'], default_prices: { AE: { price: 0.80, unit: 'L', currency: 'USD' }, OM: { price: 0.62, unit: 'L', currency: 'USD' } } },
  { id: 'no-atlantic-ocean-road', title: 'Atlantic Ocean Road', mode: 'driving', region: 'europe', countries: ['NO'],
    stops: [{ place: 'Kristiansund, Norway', at: '63.1103,7.7281' }, { place: 'Bud, Norway', at: '62.9061,6.9125' }],
    round_trip: false, distance_km: 82, days: [1, 1], best_seasons: ['summer'], suggested_month: 7,
    seasonal_notes: 'Summer brings midnight sun and calm fjord crossings.', themes: ['coastal'], ev_readiness: 'high',
    rating: 5.0, designation: 'Norwegian Scenic Route', summary: 'Eight island-hopping bridges arching across the Norwegian Sea.',
    photo_query: 'Atlantic Ocean Road Norway',
    source_ref: ['rt-no-atlantic'], default_prices: null },
  { id: 'bike-shimanami-kaido', title: 'Shimanami Kaido Cycleway', mode: 'cycling', region: 'asia', countries: ['JP'],
    stops: [{ place: 'Onomichi, Japan', at: '34.4089,133.2050' }, { place: 'Ikuchijima, Japan', at: '34.3036,133.1095' }, { place: 'Imabari, Japan', at: '34.0662,132.9978' }],
    round_trip: false, distance_km: 70, days: [1, 1], best_seasons: ['spring', 'autumn'], suggested_month: 4,
    seasonal_notes: 'Dedicated blue bike lanes cross six Seto Inland Sea bridges.', themes: ['coastal', 'historic'], ev_readiness: 'high',
    rating: 5.0, designation: 'Japan National Cycle Route', summary: 'Dedicated island-hopping cycling bridgeway across the Seto Inland Sea.',
    photo_query: 'Shimanami Kaido bridge',
    source_ref: ['rt-bike-shimanami'], default_prices: null },
];
function fakeRoadTripsSearch(qs) {
  const p = new URLSearchParams(qs || '');
  const q = (p.get('q') || '').trim().toLowerCase(), reg = p.get('region') || '', season = p.get('season') || '', mode = p.get('mode') || '', theme = p.get('theme') || '', days = p.get('days') || '', ev = p.get('ev') || '', minR = parseFloat(p.get('min_rating') || '0') || 0, sort = p.get('sort') || 'rating';
  const catalog = FAKE_ROADTRIPS.concat(rtExtraTrips);
  const matched = catalog.filter(t => {
    if (reg && t.region !== reg) return false;
    if (season && !t.best_seasons.includes(season)) return false;
    if (mode && (t.mode || 'driving') !== mode) return false;
    if (theme && !t.themes.includes(theme)) return false;
    if (ev && t.ev_readiness !== ev) return false;
    if (minR && t.rating < minR) return false;
    if (days === 'day' && t.days[1] > 1) return false;
    if (days === 'weekend' && !(t.days[0] <= 3 && t.days[1] >= 2)) return false;
    if (days === 'week' && !(t.days[0] <= 7 && t.days[1] >= 4)) return false;
    if (days === 'epic' && t.days[1] < 8) return false;
    if (q) {
      const blob = [t.id, t.title, t.region, t.countries.join(' '), t.summary, t.designation, t.seasonal_notes, t.themes.join(' '), t.stops.map(s => s.place).join(' ')].join(' ').toLowerCase();
      if (!q.split(/\s+/).every(tok => blob.includes(tok))) return false;
    }
    return true;
  }).sort((a, b) => sort === 'distance' ? a.distance_km - b.distance_km : sort === 'distance_desc' ? b.distance_km - a.distance_km : sort === 'days' ? a.days[0] - b.days[0] : sort === 'title' ? a.title.localeCompare(b.title) : b.rating - a.rating || a.title.localeCompare(b.title));
  const facets = { regions: { 'north-america': 1, europe: 1, 'middle-east': 1, asia: 1, oceania: 0, 'south-america': 0, africa: 0 }, modes: { driving: 3, cycling: 1 }, seasons: { spring: 2, summer: 1, autumn: 3, winter: 1 }, themes: { coastal: 3, mountain: 1, desert: 1, forest: 1, historic: 1, urban: 0 } };
  return {
    total: matched.length, catalog_total: catalog.length, updated: '2026-12-12',
    regions: [{ id: 'north-america', label: 'North America' }, { id: 'europe', label: 'Europe' }, { id: 'middle-east', label: 'Middle East & North Africa' }, { id: 'asia', label: 'Asia' }, { id: 'oceania', label: 'Oceania' }, { id: 'south-america', label: 'South America' }, { id: 'africa', label: 'Africa' }],
    seasons: [{ id: 'spring', label: 'Spring' }, { id: 'summer', label: 'Summer' }, { id: 'autumn', label: 'Autumn' }, { id: 'winter', label: 'Winter' }],
    themes: [{ id: 'coastal', label: 'Coastal' }, { id: 'mountain', label: 'Mountain' }, { id: 'desert', label: 'Desert' }, { id: 'forest', label: 'Forest' }, { id: 'historic', label: 'Historic' }, { id: 'urban', label: 'Urban' }],
    ev_levels: [{ id: 'high', label: 'High' }, { id: 'medium', label: 'Medium' }, { id: 'sparse', label: 'Sparse' }],
    facets, trips: matched,
  };
}
const FAKE_DEMOS = [
  { id: 'us-ev', title: 'Rockies EV & Charging', subtitle: 'Denver → Grand Junction', region: 'North America', featured: true, mode: 'estimate', saved_on: '2026-12-12', cli: 'python3 -m drivewell demo us-ev' },
  { id: 'bike-marin-climb', title: 'Cycling Marin Headlands', short: 'Cycling Marin Headlands', subtitle: 'San Francisco → Sausalito → Mount Tamalpais', region: 'North America', featured: true, mode: 'estimate', saved_on: '2026-12-12', cli: 'python3 -m drivewell demo bike-marin-climb' },
  { id: 'eu-cross-border', title: 'Europe Cross-Border', subtitle: 'Berlin → Paris', region: 'Europe', featured: true, mode: 'estimate', saved_on: '2026-12-12', cli: 'python3 -m drivewell demo eu-cross-border' },
  { id: 'metro-day', title: 'LA Full-Day Errands', subtitle: 'Santa Monica → LAX', region: 'Metro / Local', featured: true, mode: 'estimate', saved_on: '2026-12-12', cli: 'python3 -m drivewell demo metro-day' },
  { id: 'middle-east', title: 'Middle East Desert Highway', subtitle: 'Dubai → Muscat', region: 'Middle East', featured: true, mode: 'estimate', saved_on: '2026-12-12', cli: 'python3 -m drivewell demo middle-east' },
  { id: 'compare-powertrains', title: 'Compare: Gas vs PHEV vs EV', subtitle: 'Boston → Washington, DC', region: 'North America', featured: false, mode: 'compare', saved_on: '2026-12-12', cli: 'python3 -m drivewell demo compare-powertrains' },
];
const FAKE_EXPLAIN = {
  'cruising-speed': { id: 'cruising-speed', title: 'Top cruising speed', group: 'input', what: 'Limits highway cruising speed.', how: 'Uses ORNL 74-vehicle steady-speed curve.', tip: 'Slowing from 75 to 65 mph saves 10–15%.', refs: [{ id: 'ornl-speed-2013', title: 'ORNL Speed Study', url: 'https://tedb.ornl.gov/fotw/772/', verified: '2026-12-11' }] },
  'temperature-cold-starts': { id: 'temperature-cold-starts', title: 'Temperature & cold starts', group: 'input', what: 'Cold air and warm-up raise energy use.', how: 'Uses AAA/DOE temperature curves.', tip: 'Combine short cold trips.', refs: [{ id: 'ornl-speed-2013', title: 'ORNL Speed Study', url: 'https://tedb.ornl.gov/fotw/772/', verified: '2026-12-11' }] },
  'charging-taper': { id: 'charging-taper', title: 'EV fast-charging taper', group: 'output', what: 'Battery charge speed slows above 80%.', how: 'Models typical DC fast-charge taper.', tip: 'Stop near 80% on long drives.', refs: [{ id: 'ornl-speed-2013', title: 'ORNL Speed Study', url: 'https://tedb.ornl.gov/fotw/772/', verified: '2026-12-11' }] },
  'hills': { id: 'hills', title: 'Hills & elevation', group: 'input', what: 'Climbing costs gravitational energy.', how: 'Uses mass, grade, and regen recovery.', tip: 'EVs and hybrids recover most downhill energy.', refs: [{ id: 'ornl-speed-2013', title: 'ORNL Speed Study', url: 'https://tedb.ornl.gov/fotw/772/', verified: '2026-12-11' }] },
  'towing': { id: 'towing', title: 'Towing a trailer', group: 'input', what: 'Trailers add aero drag and weight.', how: 'Adds trailer CdA and rolling resistance.', tip: 'Slow down when towing.', refs: [{ id: 'ornl-speed-2013', title: 'ORNL Speed Study', url: 'https://tedb.ornl.gov/fotw/772/', verified: '2026-12-11' }] },
  'emissions': { id: 'emissions', title: 'CO₂e emissions', group: 'output', what: 'Well-to-wheel fuel and electricity emissions.', how: 'Uses regional grid intensity.', tip: 'Cleaner grids lower EV emissions.', refs: [{ id: 'desnz-2026', title: 'DESNZ 2026', url: 'https://www.gov.uk/', verified: '2026-12-11' }] },
  'cost-range': { id: 'cost-range', title: 'Cost estimate & range', group: 'output', what: 'Expected trip cost and low-high spread.', how: 'Combines route energy and local prices.', tip: 'Enter local prices for tighter accuracy.', refs: [{ id: 'desnz-2026', title: 'DESNZ 2026', url: 'https://www.gov.uk/', verified: '2026-12-11' }] },
  'factors': { id: 'factors', title: 'What drives the cost and CO₂', group: 'output', what: 'Sensitivity of cost and CO₂e to each factor.', how: 'Re-runs the trip with each factor toggled.', tip: 'Focus on the top factor first.', refs: [{ id: 'desnz-2026', title: 'DESNZ 2026', url: 'https://www.gov.uk/', verified: '2026-12-11' }] },
  'cycling-aero': { id: 'cycling-aero', title: 'Cycling aerodynamics & power', group: 'output', what: 'Aero drag, rolling resistance, and climbing power on a bike.', how: 'Uses Martin et al. (1998) cycling power equation, Heil (2001) body-mass CdA scaling, and Crouch et al. (2017) drag data.', tip: 'Tighter kit and a lower position save more watts than shaving a kilogram off the bike.', refs: [{ id: 'martin-1998-cycling', title: 'Martin et al. (1998) Road Cycling Power Model', url: 'https://pubmed.ncbi.nlm.nih.gov/28121252/', verified: '2026-12-12' }] },
  'cycling-physiology': { id: 'cycling-physiology', title: 'Cyclist physiology, zones & fueling', group: 'output', what: 'VO₂ max, FTP, heart-rate/power zones, carb vs. fat mix, TSS, and hydration.', how: 'Couples ACSM cycling VO₂, Karvonen/Swain HRR-VO₂R zones, Weir/Peronnet-Massicotte stoichiometry, and Sawka sweat loss.', tip: 'Eat 50-70 g of carbs per hour on rides over 90 minutes.', refs: [{ id: 'swain-1997-vo2r', title: 'Swain & Leutholtz (1997) Heart Rate Reserve vs. VO2R', url: 'https://pubmed.ncbi.nlm.nih.gov/9074999/', verified: '2026-12-12' }] },
};
function fakeExplore(body) {
  const lab = body.lab, u = (body.params && body.params.units) || 'metric';
  const ref = [{ id: 'ornl-speed-2013', title: 'ORNL Speed Study', url: 'https://tedb.ornl.gov/fotw/772/' }];
  if (lab === 'speed') return { lab, title: 'Cruising Speed vs. Cost, CO2 & Time', subtitle: 'Drag rises with speed squared.', units: u, currency: u === 'us' ? 'USD' : 'EUR', baseline_speed: u === 'us' ? 60 : 100,
    params: { speed_unit: u === 'us' ? 'mph' : 'km/h' },
    selected: { speed: body.params.speed || (u === 'us' ? 70 : 120), cost: 22.5, minutes: 171 }, points: [{ speed: 70, speed_unit: u === 'us' ? 'mph' : 'km/h', cost: 17, minutes: 240 }, { speed: 100, speed_unit: u === 'us' ? 'mph' : 'km/h', cost: 19.4, minutes: 200 }, { speed: 120, speed_unit: u === 'us' ? 'mph' : 'km/h', cost: 22.5, minutes: 171 }, { speed: 140, speed_unit: u === 'us' ? 'mph' : 'km/h', cost: 26.8, minutes: 150 }],
    kpis: [{ id: 'cost', label: 'Trip cost', value: '$22.50', delta: '+15.8% vs 100 km/h' }], takeaway: 'Cruising faster costs more.', references: ref };
  if (lab === 'temp') return { lab, title: 'Temperature & Short-Trip Cold Starts', subtitle: 'Cold starts add fixed warm-up fuel.', units: u,
    selected: { temp: u === 'us' ? 20 : -5 }, points: [{ temp: u === 'us' ? 5 : -15, temp_unit: u === 'us' ? '°F' : '°C', gas_pct: 32, hybrid_pct: 36, ev_pct: 55 }, { temp: u === 'us' ? 70 : 21, temp_unit: u === 'us' ? '°F' : '°C', gas_pct: 2, hybrid_pct: 0, ev_pct: 0 }],
    errands_comparison: { many_label: '5×5 km', single_label: '1×25 km', many: { gas_pct: 29 }, single: { gas_pct: 7 }, gas_extra_pct: 20 },
    kpis: [{ id: 'gas', label: 'Gasoline change', value: '+29%', delta: '9.8 L/100 km' }], takeaway: 'Combine cold errands.', references: ref };
  if (lab === 'charging') return { lab, title: 'EV Fast-Charging Taper', subtitle: 'Power tapers past 80%.', units: u,
    points: [{ soc_pct: 0, car_kw: 140, charger_kw: 150, actual_kw: 140, in_window: false }, { soc_pct: 10, car_kw: 150, charger_kw: 150, actual_kw: 150, in_window: true }, { soc_pct: 80, car_kw: 70, charger_kw: 150, actual_kw: 70, in_window: true }, { soc_pct: 100, car_kw: 15, charger_kw: 150, actual_kw: 15, in_window: false }],
    comparison: { two_to_80: { total_minutes: 64.8, minutes_per_100: 10.8, minutes_per_100_unit: 'min/100 km' }, one_to_100: { total_minutes: 57.0, minutes_per_100: 14.7, minutes_per_100_unit: 'min/100 km' } },
    kpis: [{ id: 'plug', label: 'Time on plug', value: '27.4 min', delta: '32.4 min incl. stop' }], takeaway: 'Two 10→80% stops beat one 10→100%.', references: ref };
  if (lab === 'towing') return { lab, title: 'Hills, Regen, Towing, Wind & Rain', subtitle: 'Wheel-force physics.', units: u,
    vehicles: { gas: { label: 'Gasoline car', regen_pct: 0, total_pct: 18, breakdown: { hills: { pct: 8 }, wind: { pct: 6 }, rain: { pct: 0 }, towing: { pct: 4 } } },
      hybrid: { label: 'Hybrid car', regen_pct: 65, total_pct: 12, breakdown: { hills: { pct: 3 }, wind: { pct: 6 }, rain: { pct: 0 }, towing: { pct: 3 } } },
      ev: { label: 'Electric car', regen_pct: 65, total_pct: 14, breakdown: { hills: { pct: 3 }, wind: { pct: 7 }, rain: { pct: 0 }, towing: { pct: 4 } } } },
    kpis: [{ id: 'gas', label: 'Gas impact', value: '+18%', delta: '0% regen' }], takeaway: 'Regen recovers hill energy.', references: ref };
  if (lab === 'grid') return { lab, title: 'Grid CO2 & EV vs. Hybrid Crossover', subtitle: 'Well-to-wheel CO2e.', units: u, rate_unit: u === 'us' ? 'g/mi' : 'g/km',
    selected: { grid_g_per_kwh: body.params.country === 'CA' ? 205 : 401, ev_g_per_dist: 70, hybrid_g_per_dist: 136, gas_g_per_dist: 225 }, crossovers: { beats_hybrid_below_g_per_kwh: 785, beats_gas_below_g_per_kwh: 1291 },
    points: [{ grid_g_per_kwh: 0, ev_g_per_dist: 0, hybrid_g_per_dist: 136, gas_g_per_dist: 225 }, { grid_g_per_kwh: 900, ev_g_per_dist: 157, hybrid_g_per_dist: 136, gas_g_per_dist: 225 }],
    kpis: [{ id: 'ev', label: 'EV emissions', value: '70 g/km', delta: '-69% vs gas' }], takeaway: 'EV beats hybrid on most grids.', references: ref };
  if (lab === 'cycling') {
    const bp = body.params || {};
    const z = Number(bp.zone || 2);
    const clothing = bp.clothing || 'fitted_kit';
    const bikeWt = Number(bp.bike_weight || (u === 'us' ? 21 : 9.5));
    const riderWt = Number(bp.rider_weight || (u === 'us' ? 165 : 75));
    const vo2 = Number(bp.vo2_max || 48);
    const altVal = Number(bp.altitude || 0);
    const altM = u === 'us' ? altVal / 3.28084 : altVal;
    const altFactor = Math.max(0.55, Math.min(1.0, 1.0 - 0.0638 * (altM / 1000) - 0.00157 * ((altM / 1000) ** 2)));
    const tempVal = bp.temp != null ? Number(bp.temp) : (u === 'us' ? 68 : 20);
    const tempC = u === 'us' ? (tempVal - 32) * 5 / 9 : tempVal;
    const humPct = bp.humidity != null ? Number(bp.humidity) : 50;
    const intake = bp.intake != null ? Number(bp.intake) : 30;
    const maxGrade = bp.max_grade != null ? Number(bp.max_grade) : 8;
    const ftpSea = 218;
    const ftpAlt = Math.round(ftpSea * altFactor);
    const zones = [
      { zone: 1, name: 'Recovery', hr_low: 122, hr_high: 134, power_w: 109, carb_pct: 30 },
      { zone: 2, name: 'Endurance', hr_low: 134, hr_high: 147, power_w: 148, carb_pct: 50 },
      { zone: 3, name: 'Tempo', hr_low: 147, hr_high: 160, power_w: 179, carb_pct: 70 },
      { zone: 4, name: 'Threshold', hr_low: 160, hr_high: 172, power_w: 209, carb_pct: 85 },
      { zone: 5, name: 'VO2 Max', hr_low: 172, hr_high: 185, power_w: 244, carb_pct: 95 },
    ];
    const zObj = zones.find(x => x.zone === z) || zones[1];
    const cda = clothing === 'jacket' ? 0.465 : clothing === 'skinsuit' ? 0.370 : 0.388;
    const dragDelta = clothing === 'jacket' ? 48 : clothing === 'skinsuit' ? 12 : 26;
    const spUnit = u === 'us' ? 'mph' : 'km/h';
    const distUnit = u === 'us' ? 'mi' : 'km';
    const climbUnit = u === 'us' ? 'ft' : 'm';
    const altUnit = u === 'us' ? 'ft' : 'm';
    const tempUnit = u === 'us' ? '°F' : '°C';
    const distVal = Number(bp.distance || (u === 'us' ? 30 : 50));
    const climbVal = Number(bp.climb != null ? bp.climb : (u === 'us' ? 1640 : 500));
    const elevSeries = [
      { climb_m: 0, climb: 0, climb_unit: climbUnit, kcal: 1100, bananas: 10.5, burritos: 1.7, cost: 4.95, saddle_min: 143 },
      { climb_m: 500, climb: u === 'us' ? 1640 : 500, climb_unit: climbUnit, kcal: 1392, bananas: 13.3, burritos: 2.1, cost: 6.27, saddle_min: 164 },
      { climb_m: 2500, climb: u === 'us' ? 8202 : 2500, climb_unit: climbUnit, kcal: 2560, bananas: 24.4, burritos: 3.9, cost: 11.52, saddle_min: 249 },
    ];
    const powerSpeedPts = [
      { speed: u === 'us' ? 6 : 10, total_w: 18, aero_w: 5, rolling_w: 13 },
      { speed: u === 'us' ? 12 : 20, total_w: 62, aero_w: 36, rolling_w: 26 },
      { speed: u === 'us' ? 18 : 30, total_w: 162, aero_w: 123, rolling_w: 39 },
      { speed: u === 'us' ? 28 : 45, total_w: 470, aero_w: 412, rolling_w: 58 },
    ];
    const glycogenPts = [
      { distance: 0, unfueled_g: 450, fueled_g: 450 },
      { distance: Math.round(distVal * 0.5), unfueled_g: 210, fueled_g: 295 },
      { distance: distVal, unfueled_g: 0, fueled_g: Math.max(0, Math.round(140 + intake * 2.5)) },
    ];
    const altitudePts = [
      { altitude: 0, ftp_w: ftpSea, flat_speed: 28.4, climb_speed: 11.2, retention_pct: 100 },
      { altitude: u === 'us' ? 6560 : 2000, ftp_w: Math.round(ftpSea * 0.857), flat_speed: 27.6, climb_speed: 9.8, retention_pct: 85.7 },
      { altitude: u === 'us' ? 13120 : 4000, ftp_w: Math.round(ftpSea * 0.65), flat_speed: 26.2, climb_speed: 7.9, retention_pct: 65.0 },
    ];
    const cad34x28 = maxGrade >= 12 ? 52 : 69;
    return { lab, title: 'Cycling Energy, Aero & Physiology', subtitle: 'Human-powered cycling physics.', units: u, currency: 'USD',
      params: { distance: distVal, distance_unit: distUnit, climb: climbVal, climb_unit: climbUnit, wind: bp.wind || 0, wind_unit: spUnit, altitude: altVal, altitude_unit: altUnit, temp: tempVal, temp_unit: tempUnit, humidity: humPct, intake, max_grade: maxGrade, rider_weight: riderWt, bike_weight: bikeWt, weight_unit: u === 'us' ? 'lb' : 'kg', bike_aero: bp.bike_aero || 'road', position: bp.position || 'hoods', clothing, helmet: bp.helmet || 'standard', vo2_max: vo2, resting_hr: Number(bp.resting_hr || 58), max_hr: Number(bp.max_hr || 185), zone: z, carb_price: bp.carb_price || 0.45 },
      selected: { climb_m: 500, climb: climbVal, climb_unit: climbUnit, kcal: 1392, carbs_g: 180, bananas: 13.3, burritos: 2.1, cost: 6.27, saddle_min: 164 },
      series: elevSeries,
      breakdown: { flat_kcal: 1100, climb_kcal: 292, wind_kcal: 0, total_kcal: 1392 },
      aero: { cda_m2: cda, crr: 0.0045, flat_speed: u === 'us' ? 17.6 : 28.4, flat_speed_unit: spUnit, climb_speed: u === 'us' ? 7.0 : 11.2, climb_speed_unit: spUnit, aero_w: 94, rolling_w: 28, gravity_w: 26, aero_pct: 64, total_w: zObj.power_w, drag_delta_w: dragDelta },
      physiology: { vo2_max: vo2, vo2_class: 'Good', ftp_w: ftpAlt, w_per_kg: Number((ftpAlt / 75).toFixed(2)), resting_hr: Number(bp.resting_hr || 58), max_hr: Number(bp.max_hr || 185), zone: z, zone_name: zObj.name, target_power_w: zObj.power_w, target_hr_bpm: Math.round((zObj.hr_low + zObj.hr_high) / 2), intensity_factor: Number((zObj.power_w / ftpAlt).toFixed(2)), tss: 118, recovery_hours: 41, carb_pct: zObj.carb_pct, fat_pct: 100 - zObj.carb_pct, carbs_g: 180, carbs_g_per_hr: 68, fat_g: 80, hydration_l: 1.6, zones },
      performance: {
        vam_m_per_h: 640, vam: u === 'us' ? 2100 : 640, vam_unit: u === 'us' ? 'ft/h' : 'm/h', vam_label: 'Recreational',
        aero_crossover: u === 'us' ? 10.6 : 17.1, speed_unit: spUnit,
        marginal_gains: [
          { id: 'weight', label: 'Drop 1 kg bike weight', time_saved_min: 0.8, watts_saved_climb: 2 },
          { id: 'clothing', label: 'Switch to aero skinsuit', time_saved_min: 3.1, watts_saved_flat: 9 },
          { id: 'position', label: 'Ride in drops (vs. hoods)', time_saved_min: 6.4, watts_saved_flat: 21 },
          { id: 'tires', label: 'Faster road tires (-0.0015 Crr)', time_saved_min: 2.2, watts_saved_flat: 8 },
        ],
        gearing: { max_grade_pct: maxGrade, steep_speed: u === 'us' ? 5.8 : 9.4, speed_unit: spUnit, min_ratio_75: 1.05, min_ratio_85: 0.92, recommended_gear: maxGrade >= 12 ? '30x34' : '34x32', cadence_34x28: cad34x28, note: cad34x28 < 65 ? 'Below 65 rpm on 34x28; easier cassette recommended.' : '' },
      },
      fueling: {
        start_glycogen_g: 450, intake_g_per_hr: intake, recommended_g_per_hr: 60,
        gut_mix: intake > 60 ? 'Dual-source glucose:fructose (60-90 g/h)' : 'Single-source carbs (up to 60 g/h)',
        bonk_unfueled: u === 'us' ? 27 : 44, bonk_fueled: null, distance_unit: distUnit,
        end_glycogen_pct: 48, end_glycogen_unfueled_pct: 0,
        sweat_l_per_hr: 0.82, hydration_l: 2.2, bottles_500ml: 4.4, bottles_750ml: 2.9,
        sodium_mg_per_hr: 656, total_sodium_mg: 1793,
      },
      environment: {
        altitude_m: Math.round(altM), altitude: altVal, altitude_unit: altUnit,
        air_density_kg_m3: Number((1.225 * Math.exp(-altM / 8500)).toFixed(3)),
        altitude_retention_pct: Number((altFactor * 100).toFixed(1)),
        ftp_sea_w: ftpSea, ftp_alt_w: ftpAlt,
        altitude_power_loss_pct: Number(((1 - altFactor) * 100).toFixed(1)),
        temp_c: Math.round(tempC), temp: tempVal, temp_unit: tempUnit,
        humidity_pct: humPct, apparent_temp: tempVal + (tempC >= 26 ? 3 : 0),
        heat_stress: tempC >= 28 ? 'High' : 'Low', hr_drift_bpm: tempC >= 28 ? 11 : 6,
        training_effect: 3.6, training_effect_label: 'Improving',
      },
      comparison: {
        vs_driving: { car_fuel_cost: 6.60, net_money_saved: 0.33, car_co2_kg: 9.2, co2_saved_kg: 8.1, car_drive_min: 55, time_diff_min: 109 },
        annual: { rides_per_year: 52, distance: distVal * 52, distance_unit: distUnit, kcal: 72384, money_saved: 343.2, co2_saved_kg: 421, weekly_min: 164, health_note: 'WHO HEAT / Kelly et al. (2014): ~100 min/week of cycling is linked to ~10% lower all-cause mortality risk.' },
      },
      charts: {
        elevation: { points: elevSeries, climb_unit: climbUnit, selected_x: climbVal, selected_y: 1392 },
        power_speed: { points: powerSpeedPts, speed_unit: spUnit, crossover_speed: u === 'us' ? 10.6 : 17.1, selected_speed: u === 'us' ? 17.6 : 28.4, selected_w: zObj.power_w },
        glycogen: { points: glycogenPts, distance_unit: distUnit, start_g: 450, bonk_unfueled: u === 'us' ? 27 : 44, bonk_fueled: null, intake_g_per_hr: intake },
        altitude: { points: altitudePts, altitude_unit: altUnit, selected_altitude: altVal, selected_ftp_w: ftpAlt },
      },
      kpis: [
        { id: 'energy', label: 'Total energy', value: '1,392 kcal', raw: 1392, delta: '~180 g carbs' },
        { id: 'time', label: 'Ride time', value: '2h 44m', raw: 164, delta: '28.4 km/h flat' },
        { id: 'power', label: 'Target effort', value: `${zObj.power_w} W`, raw: zObj.power_w, delta: `Z${z} ${zObj.name}` },
        { id: 'snacks', label: 'Snacks', value: '~13 bananas', raw: 13.3, delta: 'or ~2.1 burritos' },
        { id: 'tss', label: 'Training load', value: 'TSS 118', raw: 118, delta: '~41 h recovery' },
      ],
      takeaway: 'Climbing adds 292 kcal with 0% downhill regen.', references: ref };
  }
  return { lab: 'trip', title: 'What-If on Your Current Trip', subtitle: 'Calculated locally.', units: u, currency: 'USD',
    baseline: { cost: 25, co2_kg: 50, energy: 26, energy_unit: 'L', minutes: 180 }, scenario: { cost: 22, co2_kg: 44, energy: 23, energy_unit: 'L', minutes: 195 },
    deltas: { cost: -3, cost_pct: -12, co2_kg: -6, co2_pct: -12, energy: -3, energy_pct: -11.4, minutes: 15 },
    kpis: [{ id: 'cost', label: 'Trip cost', value: '$22.00', delta: '-$3.00 (-12.0%)' }], takeaway: 'Lower speed saves $3.00.', references: ref };
}
const fetch = async (path, o) => { if (offline) throw new TypeError('Failed to fetch'); asked.push(path); const name = path.split('?')[0];
  if (name === '/api/demos') return { ok: true, status: 200, json: async () => FAKE_DEMOS };
  if (name === '/api/demo') {
    const id = new URLSearchParams(path.split('?')[1]).get('id'), meta = FAKE_DEMOS.find(d => d.id === id) || FAKE_DEMOS[0];
    const isCmp = meta.mode === 'compare';
    if (id === 'bike-marin-climb') {
      const baseRes = JSON.parse(fs.readFileSync(answers[0]));
      const bikeResult = {
        ...baseRes,
        vehicle: 'Bicycle (human-powered, carb-fueled)',
        vehicle_kind: 'bicycle',
        units: 'us',
        distance: 39.8,
        distance_unit: 'mi',
        duration_s: 12835,
        time: { driving_s: 12835, charging_s: 0, stops_s: 0, ferry_wait_s: 0, total_s: 12835 },
        cost: { estimate: 9.17, low: 9.17, high: 9.17, currency: 'USD' },
        total_cost: 9.17,
        energy: { amount: 2038, unit: 'kcal' },
        fuel: { needs: 'cyclist carbs (food calories)', kind: 'carbs', explained: 'cyclist carbs (food calories)' },
        consumption: { ...baseRes.consumption, value: 51.3, unit: 'kcal/mi', rated: 35.4, figures: '35.4 kcal/mi flat baseline', details: 'typical human-powered cycling energy', used: '51.3 kcal/mi on this trip' },
        emissions: { ...baseRes.emissions, exhaust_kg: 0.0, total_kg: 1.49, exhaust: '0.0 lb (0.0 kg)', total: '3.3 lb (1.5 kg)', exhaust_per_distance: 0, total_per_distance: 37, per: 'g/mi', grids: [] },
        tank: { ...baseRes.tank, capacity: 1500, capacity_assumed: false, unit: 'kcal', start: 1500, start_share: 1.0, range: null, reserve: 188, arrive: 188, arrive_share: 0.125, needs_refuel: true, warnings: [] },
        fills: [{ at: 'snack & water stop around 16 mi', where: '16 mi', distance: 15.5, suggested: true, bought: 726, bought_share: 0.484, level_before_share: 0.224, level_after_share: 0.708, country: 'US', yours: null, station: null, unit_price: 0.45, cost: 3.27, lat: null, lon: null, virtual: true }],
        bike: { kcal: 2038, carbs_g: 510, bananas: 19.4, gels: 20.4, burritos: 3.1, croissants: 7.5, climbing_kcal: 438, wind_kcal: 198, rain_kcal: 0, avg_speed_kmh: 18.0, avg_speed_mph: 11.2, glycogen_tank_kcal: 1500, snack_stops: 1, bonk_risk: true, price_per_100kcal: 0.45, vam_m_per_h: 590, hydration_l: 2.6, bottles_750ml: 3.5, total_sodium_mg: 2080, carbs_g_per_hr: 72, gut_mix: 'Dual-source glucose:fructose (60-90 g/h)', co2_saved_vs_car_kg: 11.8, quip: 'Fueled by ~19 bananas (or 3.1 burritos) for 2,038 kcal of leg power, including 438 kcal of gravity tax.' },
      };
      const bikeTrip = { stops: [{ place: 'San Francisco, CA', at: '37.806500,-122.465000' }, { place: 'Sausalito, CA', at: '37.859100,-122.485300' }, { place: 'Mount Tamalpais, CA', at: '37.923500,-122.596500' }], round_trip: true, units: 'us', currency: 'USD', cars: [{ preset: 'bicycle' }] };
      return { ok: true, status: 200, json: async () => ({ ...meta, trip: bikeTrip, result: bikeResult }) };
    }
    const trip = isCmp
      ? { stops: [{ place: 'Boston, MA', at: '42.360100,-71.058900' }, { place: 'Washington, DC', at: '38.907200,-77.036900' }], cars: [{ mpg: 32 }, { kwh100km: 17 }] }
      : { stops: [{ place: 'Denver, CO', at: '39.739200,-104.990300' }, { place: 'Grand Junction, CO', at: '39.063900,-108.550600' }], cars: [{ kwh100km: 17 }], ...(id === 'middle-east' ? { price_for: ['AE=0.80 USD/L'] } : {}) };
    const result = isCmp && answers[1] ? JSON.parse(fs.readFileSync(answers[1])) : JSON.parse(fs.readFileSync(answers[0]));
    return { ok: true, status: 200, json: async () => ({ ...meta, trip, result }) };
  }
  if (name === '/api/explain') { if (explainHold) { const waitFor = explainHold; explainHold = null; await waitFor; } return { ok: true, status: 200, json: async () => FAKE_EXPLAIN }; }
  if (name === '/api/commute') {
    const req = JSON.parse(o.body);
    bodies.push({ _endpoint: '/api/commute', ...req });
    const mode = req.mode || 'weekly', trips = req.trips || 5, wk = req.weeks_per_year || 52;
    const we = req.weekends || 0, wd = mode === 'dates' ? 3 : Math.max(0, trips - we);
    const ann = mode === 'weekly' ? trips * wk : mode === 'monthly' ? trips * 12 : trips;
    return { ok: true, status: 200, json: async () => ({
      commute: {
        mode, headline: mode, round_trip: req.round_trip !== false, trips: mode === 'dates' ? 3 : trips,
        weekdays: wd, weekends: we, weeks_per_year: wk, depart_time: req.depart_time || '08:00',
        return_time: req.round_trip !== false ? (req.return_time || '17:00') : null,
        seasonal: req.seasonal !== false, seasonal_active: req.seasonal !== false,
        weather_basis: req.seasonal !== false ? '12-month seasonal weather (2021-2025 ERA5 average)' : 'seasonal weather off',
        summer_price_adjust: req.summer_price_adjust || 0, currency: 'USD', distance_unit: 'km', energy_unit: 'L',
        per_trip: { cost: 4.5, energy_cost: 4.5, extras_cost: 0, road_charges_cost: 0, distance: 40, energy: 3.0, kwh: 0, driving_s: 2700, co2_kg: 8.8, weekday_cost: 4.6, weekend_cost: we ? 4.2 : null },
        periods: mode === 'dates'
          ? { dates: { trips: 3, start: '2026-12-16', end: '2026-12-20', distance: 120, energy: 9, kwh: 0, driving_s: 8100, energy_cost: 13.5, extras_cost: 0, road_charges_cost: 0, cost: 13.5, co2_kg: 26.4, fillups: 0.2 } }
          : {
              weekly: { trips: mode === 'weekly' ? trips : ann / wk, distance: 200, energy: 15, kwh: 0, driving_s: 13500, energy_cost: 22.5, extras_cost: 0, road_charges_cost: 0, cost: 22.5, co2_kg: 44, fillups: 0.3 },
              monthly: { trips: ann / 12, distance: 866, energy: 65, kwh: 0, driving_s: 58500, energy_cost: 97.5, extras_cost: 0, road_charges_cost: 0, cost: 97.5, co2_kg: 190, fillups: 1.5 },
              annual: { trips: ann, distance: ann * 40, energy: ann * 3, kwh: 0, driving_s: ann * 2700, energy_cost: ann * 4.5, extras_cost: 0, road_charges_cost: 0, cost: ann * 4.5, co2_kg: ann * 8.8, fillups: ann * 0.07 },
            },
        monthly: [
          { month: 1, year: 2026, label: 'Jan', trips: 20, cost: 105, energy_cost: 105, energy: 70, co2_kg: 205, avg_temp_c: -2, summer_adjusted: false },
          { month: 7, year: 2026, label: 'Jul', trips: 20, cost: 92, energy_cost: 92, energy: 61, co2_kg: 180, avg_temp_c: 24, summer_adjusted: Boolean(req.summer_price_adjust) },
        ],
        seasonal_spread: { highest: { label: 'Jan', cost: 105, avg_temp_c: -2 }, lowest: { label: 'Jul', cost: 92, avg_temp_c: 24 }, diff: 13 },
        cadence: 'about 1 fill-up every 14.5 commute round trips',
        notes: req.summer_price_adjust ? [`+${req.summer_price_adjust}% summer price adjustment applied to May-Sep months`] : [],
      },
      references: [],
    }) };
  }
  if (name === '/api/roadtrips') {
    if (rtHold) { const waitFor = rtHold; rtHold = null; await waitFor; }
    if (o && o.signal && o.signal.aborted) throw new Error('aborted');
    return { ok: true, status: 200, json: async () => fakeRoadTripsSearch(path.split('?')[1]) };
  }
  if (name === '/api/roadtrip') {
    if (rtDetailHold) { const waitFor = rtDetailHold; rtDetailHold = null; await waitFor; }
    if (o && o.signal && o.signal.aborted) throw new Error('aborted');
    const qp = new URLSearchParams(path.split('?')[1]);
    const id = qp.get('id'), useSeason = qp.get('season_date') === '1';
    const trip = FAKE_ROADTRIPS.find(t => t.id === id);
    if (!trip) return { ok: false, status: 404, json: async () => ({ error: 'unknown road trip' }) };
    const sources = (trip.source_ref || []).map(k => FAKE_ROADTRIP_SOURCES[k]).filter(Boolean);
    const enriched = {
      ...trip,
      sources,
      ...(id === 'no-atlantic-ocean-road' || id === 'bike-shimanami-kaido' ? {} : {
        links: {
          google_maps: `https://www.google.com/maps/dir/?api=1&origin=${encodeURIComponent(trip.stops[0].at)}&destination=${encodeURIComponent(trip.round_trip ? trip.stops[0].at : trip.stops.at(-1).at)}&travelmode=driving`,
          photos: `https://commons.wikimedia.org/w/index.php?search=${encodeURIComponent(trip.photo_query || trip.title)}&title=Special%3AMediaSearch&type=image`,
          osm: `https://www.openstreetmap.org/directions?engine=fossgis_osrm_car&route=${trip.stops[0].at};${trip.stops.at(-1).at}`,
        },
      }),
    };
    const state = {
      stops: trip.stops.map(s => ({ place: s.place, at: s.at })),
      round_trip: Boolean(trip.round_trip),
      mode: trip.mode || 'driving',
      ...(useSeason ? { depart: `2027-${String(trip.suggested_month).padStart(2, '0')}-15T08:00` } : {}),
      ...(trip.default_prices ? { price_for: Object.entries(trip.default_prices).sort().map(([cc, sp]) => `${cc}=${sp.price} ${sp.currency}/${sp.unit}`) } : {}),
      trip_meta: { id: trip.id, title: trip.title, seasonal_notes: trip.seasonal_notes, designation: trip.designation, rating: trip.rating, sources },
    };
    return { ok: true, status: 200, json: async () => ({ trip: enriched, state }) };
  }
  if (name === '/api/explore') { exploredBody = JSON.parse(o.body); if (exploreError) { const err = exploreError; exploreError = null; return { ok: false, status: err.status || 400, json: async () => ({ error: err.error }) }; } return { ok: true, status: 200, json: async () => fakeExplore(exploredBody) }; }
  if (path === '/api/optimize') { orderBody = JSON.parse(o.body); if (busy) return { ok: false, status: 409, json: async () => ({ error: 'another one is running' }) };
    const bytes = new TextEncoder().encode(JSON.stringify({ progress: 'Reading your route', requests: 1, limit: 60 }) + '\n' + JSON.stringify({ result: JSON.parse(fs.readFileSync(answers[1])) }) + '\n');
    const parts = [bytes.slice(0, 20), bytes.slice(20, 90), bytes.slice(90)];      // lines arrive in pieces
    return { ok: true, status: 200, body: { getReader: () => ({ read: async () => hang && parts.length === 1 ? new Promise((_, no) => o.signal.addEventListener('abort', () => no(new Error('aborted')))) : parts.length ? { done: false, value: parts.shift() } : { done: true } }) } }; }
  if (ordering && path === '/api/estimate') { const sent = JSON.parse(o.body), r = JSON.parse(fs.readFileSync(answers[0])); bodies.push({ fill: [], ...sent });
    const n = r.stops.length; r.stops = sent.stops.map((t, i) => /^-?[\d.]+,-?[\d.]+$/.test(t) ? r.stops.find(s => s.lat.toFixed(6) + ',' + s.lon.toFixed(6) === t) : r.stops[i % n]); return streamed(r, o.signal); }
  if (name === '/api/suggest') { if (path.includes('outage')) return { ok: false, status: 502, json: async () => ({ error: 'x' }) };
    const q = new URLSearchParams(path.split('?')[1]).get('q'); return { ok: true, json: async () => [1, 2].map(n => ({ name: q, address: q + ' Street, Town ' + n, lat: 50 + n, lon: 4, precision: 'address', note: null })) }; }
  if (path === '/api/compare') { compareBody = JSON.parse(o.body); return streamed(JSON.parse(fs.readFileSync(answers[1])), o.signal); }
  if (path === '/api/import') { sentFile = JSON.parse(o.body); if (importError) { const err = importError; importError = null; return { ok: false, status: 400, json: async () => ({ error: err }) }; } return { ok: true, status: 200, json: async () => opened }; }
  if (path === '/api/export') { const b = JSON.parse(o.body); if (b.result) { exportedResult = b; return { ok: true, status: 200, json: async () => ({ text: b.format === 'summary' ? '# Trip summary\n- Cost: $20' : '<gpx/>', ext: b.format }) }; } exported = b; return { ok: true, status: 200, json: async () => ({ text: 'x' }) }; }
  if (name === '/api/cars') {
    const q = (new URLSearchParams(path.split('?')[1]).get('q') || '').toLowerCase();
    if (q.includes('bike') || q.includes('bicyc')) return { ok: true, json: async () => [{ year: '2026', make: 'Human-Powered', model: 'Bicycle', first: '2026', last: '2026', year_given: false, markets: ['worldwide', 'preset'], preset: 'bicycle', kind: 'bicycle', label: 'Bicycle (human-powered, carb-fueled)' }] };
    return { ok: true, json: async () => CARS['/api/cars'] };
  }
  if (CARS[name]) { if (path.includes('year=2026&make=Honda')) await new Promise(r => setTimeout(r, 40)); return { ok: true, json: async () => CARS[name] }; }
  if (path === '/api/estimate') bodies.push({ fill: [], ...JSON.parse(o.body) });
  if (path.startsWith('/api/search')) return { ok: true, json: async () => [1, 2].map(n => ({ name: 'Main ' + n, address: '12 Main Street, Town ' + n, lat: 40 + n, lon: -70, precision: 'address', note: null })) };
  if (path.startsWith('/api/reverse')) { const q = new URLSearchParams(path.split('?')[1]); return { ok: true, json: async () => ({ name: 'x', address: 'Near ' + q.get('lat'), lat: +q.get('lat'), lon: +q.get('lon'), precision: 'address', note: null }) }; } return path === '/api/estimate' ? answer(o.signal) : { ok: true, status: 200, json: async () => [] }; };
(async () => {
  const stored = {};
  let copiedText = null;
  const nav = { language: 'en-US', clipboard: { writeText: async t => { copiedText = t; } } };
  const winListeners = {};
  let winResizeCount = 0;
  const winBase = {
    addEventListener(type, f){ (winListeners[type] ||= []).push(f); },
    dispatchEvent(ev){
      if (ev && ev.type === 'resize') winResizeCount++;
      for (const f of [...(winListeners[ev && ev.type] || [])]) f(ev);
      return true;
    },
  };
  const win = Object.assign(winBase, withMap || ordering || whole ? { L } : offline ? { location: { protocol: 'file:', pathname: '/My%20Files/trip/drivewell/static/index.html' } } : {});
  const p = run(document, win, fetch, class extends Node { constructor(t, v){ super('option'); this.textContent = t; this.value = v; } }, Node, { getItem: k => stored[k] ?? null, setItem(k, v){ stored[k] = v; } }, nav);
  await new Promise(r => setTimeout(r, 20));
  const wait = () => new Promise(r => setTimeout(r, 5)), must = (ok, what) => { if (!ok) throw new Error(what); };
  if (offline) { must(!ids.offline.hidden && ids.serveCmd.textContent === 'cd "/My Files/trip" && python3 -m drivewell serve' && ids.status.textContent.startsWith('Not connected'), 'explains how to start it'); console.log('offline ok'); return; }
  if (errors) {
    const settle = async () => { for (let i = 0; i < 6; i++) await wait(); }, said = JSON.parse(fs.readFileSync(answers[2])), status = () => ids.status.textContent;
    const press = async () => { ids.form.onsubmit({ preventDefault(){} }); await settle(); }, at = (box, what) => must(document.focused === box && box.attrs['aria-invalid'] === 'true' && ids.status.className === 'error', what + ': ' + status());
    const note = box => { const up = []; for (let n = box; n; n = n.parent) up.push(...n.children.filter(c => c instanceof Node)); return up.flatMap(walk).find(n => n.id === box.attrs['aria-describedby']); }, button = has => ids.status.children.find(b => b.textContent.includes(has));
    ids.temp_on.checked = true; ids.temp_mode.value = 'weather'; ids.ferries.checked = true; carMode = 'manual'; ids.consUnit.value = 'l100km';
    const [from, to] = p.stops.map(s => s.input);
    await press(); at(from, 'starts with the first stop'); must(!bodies.length, 'nothing is sent');
    from.keyIn('Tokyo'); must(!from.attrs['aria-invalid'] && status() === 'Press Estimate to go on.', 'fixing it clears the message: ' + status());
    await press(); at(to, 'then the destination'); to.keyIn('Osaka');
    await press(); at(ids.cons, 'then the car'); ids.cons.keyIn('6');
    // a price that can't be looked up: to its box, which has to be filled before going on
    failNext = said.price; await press();
    const [row] = p.ownPrices;
    at(row.box, 'goes to the price box'); must(ids.moneyBox.open && p.ownPrices.length === 1 && row.where === 'JP' && row.currency === 'JPY' && row.unit === 'L', 'in the right currency and unit: ' + row.need);
    must(/^Enter the price of petrol in Japan, in JPY per litre\.$/.test(row.need) && status() === "There's no price to look up for Japan. Enter yours to go on.", 'and says what it needs: ' + row.need + status());
    must(walk(ids.ownPrices).some(n => n.className === 'problem' && n.attrs.role === 'alert' && n.textContent === row.need && n.id === row.box.attrs['aria-describedby']), 'beside the box');
    const sent = bodies.length; document.focused = null; await press(); at(p.ownPrices[0].box, 'asks again'); must(bodies.length === sent, 'and sends nothing until it is entered');
    p.ownPrices[0].box.keyIn('170'); must(!p.ownPrices[0].box.attrs['aria-invalid'], 'entered');
    failNext = said.down; await press(); must(bodies.at(-1).price_for.join() === 'JP=170 JPY/L', 'the price is sent: ' + bodies.at(-1).price_for);
    // a service that is down isn't your mistake
    must(status() === said.down.error && button('Try again') && !document.focused.attrs['aria-invalid'], 'offers another try: ' + status());
    // each setting has its own place
    for (const [name, box] of [['tank', ids.tank], ['trailer_weight', ids.trailer_weight], ['max_speed', ids.max_speed], ['depart', ids.depart]]) {
      failNext = said[name]; await press(); at(box, name); must(box.closest('details') === null || box.closest('details').open, name + ' is opened'); must(note(box) && note(box).textContent === said[name].error, name + ' has its message');
    }
    failNext = said.stop; await press(); at(to, 'the stop that was not found');
    ids.ferries.checked = false; failNext = said.no_route; await press(); at(ids.ferries, 'a trip that needs a ferry'); ids.ferries.checked = true;
    // your stops and figures survive a failure; a wrong one in the results is marked there, as typed
    await press(); must(status() === '' && ids.page.className === '', 'a result: ' + status());
    const inResult = id => walk(ids.result).find(n => n.id === id);
    const stay = inResult('fill-where'); stay.value = '9999km'; failNext = said.fill; stay.onkeydown({ key: 'Enter', preventDefault(){} }); await settle();
    const again = inResult('fill-where'); at(again, 'a fill-up that does not fit'); must(again.value === '9999km' && again !== stay && !p.planned.length, 'keeps what was typed');
    must(note(again) && note(again).closest('label') === null, 'alert is never inserted inside label');
    // hidden temp input on distance-only trips switches mode to enter and unhides #tempEnter
    ids.temp_mode.value = 'weather'; p.showTemp(); must(ids.tempEnter.hidden, 'tempEnter starts hidden');
    failNext = { error: "Can't look up weather without stops.", kind: 'input', field: 'temp' }; await press();
    at(ids.temp, 'temp error reveals hidden input'); must(ids.temp_mode.value === 'enter' && !ids.tempEnter.hidden, 'temp_mode switched to enter');
    ids.temp_mode.value = 'weather'; p.showTemp();
    // charge_price_for targets a fast charger row, not pump fuel; unused price (place: null) appends no blank row
    const countBefore = p.ownPrices.length;
    failNext = { error: 'Implausible fast price.', kind: 'input', field: 'charge_price_for', place: 'DE' }; await press();
    const fastRow = p.ownPrices.find(x => x.where === 'DE' && x.unit === 'fast');
    must(fastRow && document.focused === fastRow.box, 'charge_price_for targets fast charger row');
    const afterFast = p.ownPrices.length;
    const unusedBox = p.fieldOf({ field: 'price_for', place: null });
    must(p.ownPrices.length === afterFast && unusedBox === p.ownPrices[0].box, 'unused price note does not append a blank Whole trip row');
    // askPrice distinguishes fast charger rows from pump fuel rows
    p.askPrice('DE', '', undefined);
    must(p.ownPrices.filter(x => x.where === 'DE').length === 2 && p.ownPrices.some(x => x.where === 'DE' && x.unit !== 'fast'), 'askPrice keeps fast and pump rows separate');
    p.ownPrices.splice(countBefore);
    // grade field focuses <summary> inside #sec-grades, not <details>; Use and Compare with fuel in preserve focus across redo()
    if (inResult('sec-grades')) {
      const gradeTarget = p.fieldOf({ field: 'grade' });
      must(gradeTarget && gradeTarget.tag === 'summary', 'grade targets summary element');
      const homeSel = inResult('own-home');
      if (homeSel) {
        document.focused = null;
        homeSel.value = 'DE'; homeSel.onchange(); await settle();
        must(document.focused && document.focused.id === 'own-home', 'Compare with fuel in preserves focus across redo()');
      }
      const useBtn = walk(ids.result).find(n => n.tag === 'button' && n.textContent === 'Use' && n.id && n.id.startsWith('grade-'));
      if (useBtn) {
        const country = useBtn.id.split('-')[1];
        const origGrades = JSON.parse(JSON.stringify(queue[0].grades));
        for (const g of queue[0].grades) if (g.country === country) for (const row of g.rows) row.chosen = (`grade-${g.country}-${row.id}` === useBtn.id);
        document.focused = null;
        useBtn.onclick(); await settle();
        must(document.focused && document.focused.id === `grade-${country}-summary`, 'Use moves focus to grade country summary after button disappears: ' + (document.focused && document.focused.id));
        queue[0].grades = origGrades;
      }
    }
    // removing a marked stop prunes it from marked and clears error status
    ids.addStop.onclick(); const extraStop = p.stops[1];
    failNext = { error: 'Bad middle stop.', kind: 'input', field: 'stops', stop: 1 }; extraStop.input.keyIn('BadPlace'); await press();
    at(extraStop.input, 'marks middle stop');
    extraStop.remove.onclick();
    must(ids.status.className !== 'error', 'removing marked stop clears error status: ' + status());
    p.planned.push({ where: 'Kobe', amount: 'auto' }); p.prefs.own.tolls = '12'; to.keyIn('Kyoto'); must(!ids.stale.hidden && ids.result.className === 'card old', 'says the result is old');
    failNext = said.tank; await press(); must(p.planned.length === 1 && p.prefs.own.tolls === '12' && !ids.stale.hidden, 'a failure clears nothing');
    // a change while an estimate runs: its answer is already out of date when it comes
    await press(); must(status().includes('route changed') && ids.stale.hidden && ids.result.className === 'card', 'a new result is up to date: ' + status());
    for (const many of [false, true]) {
      const work = () => many ? p.compareCars() : p.estimate(); if (many) p.cars.push({ mode: 'manual', cons: '5', consUnit: 'l100km' });
      hang = 'wait'; let run = work(); await settle(); ids.adjust.keyIn('5'); must(ids.result.className === 'card busy', 'still busy'); release(); await run;
      must(!ids.stale.hidden && ids.result.className === 'card old', 'changed while it ran');
      run = work(); await settle(); release(); await run; hang = false;
      must(ids.stale.hidden && ids.result.className === 'card', 'and up to date once asked again');
    }
    p.cars.pop(); p.ownPrices.forEach(x => { x.need = ''; }); p.ownPrices.splice(1); await p.estimate();
    const act = walk(ids.result).find(n => n.tag === 'button' && n.textContent === 'Enter it'); must(act, 'a toll can be entered from its note'); act.onclick(); must(document.focused === inResult('own-tolls'), 'goes to the tolls');
    // comparing: the cars without a price are asked for, each fuel by itself
    p.cars.push({ mode: 'manual', cons: '5', consUnit: 'l100km', fuel: 'diesel' }); await p.compareCars(); await settle();
    const rows = p.ownPrices.filter(x => x.need); must(rows.map(x => x.where + x.fuel + x.unit).join() === 'JPdieselL' && document.focused === rows[0].box && status().includes('Some cars have no price yet'), 'asks for diesel too: ' + JSON.stringify(rows.map(x => x.need)) + status());
    // re-running compareCars with partial needs reuses the existing row instead of deleting and recreating it
    const firstDieselRow = rows[0];
    await p.compareCars(); await settle();
    must(p.ownPrices.filter(x => x.need)[0] === firstDieselRow, 'partial compare needs reuses existing price row');
    must(ids.result.text().includes('No price yet.') && !ids.result.text().includes('--price'), 'in plain words'); rows[0].box.keyIn('150');
    must(p.priceOptions().price_for.join() === 'JP=170 JPY/L,JP=150 JPY/L diesel', 'both are sent: ' + p.priceOptions().price_for);
    // comparison view omits dead Enter it buttons for result-only fields like tolls
    const fakeCmp = JSON.parse(JSON.stringify(p.compared));
    fakeCmp.attention = [{ text: 'Route has a toll.', field: 'tolls', retry: false, place: null }];
    p.renderCompare(fakeCmp);
    must(!walk(ids.result).some(n => n.tag === 'button' && n.textContent === 'Enter it'), 'no dead Enter it button in comparison view');
    // result-only field error before #result exists shows actionable inline problem in #extraProblem
    ids.result.replaceChildren(); p.prefs.own.tolls = 'bad';
    await p.report(Object.assign(new Error('Invalid tolls.'), { data: { field: 'tolls', kind: 'input' } }), () => {});
    must(!ids.extraProblem.hidden && ids.extraProblem.text().includes('Invalid tolls.') && walk(ids.extraProblem).some(n => n.tag === 'button' && n.textContent.includes('Clear')), 'pre-result tolls error shows inline fix in extraProblem');
    // setPlace() clears inline errors on stop inputs
    p.cars.splice(1);
    failNext = said.stop; await press(); at(to, 'marks destination before setPlace');
    p.setPlace(p.stops[1], { name: 'Osaka', address: 'Osaka, JP', lat: 34.69, lon: 135.50, precision: 'address' });
    must(!to.attrs['aria-invalid'] && ids.status.className !== 'error', 'setPlace clears inline error on stop input');
    // fixed.charge_price and pre-result stop_time route inline to #extraProblem
    p.cars[0].fixed = { charge_price: 'bad' };
    await p.report(Object.assign(new Error('Bad car charge price.'), { data: { field: 'charge_price', kind: 'input' } }), () => {});
    must(!ids.extraProblem.hidden && walk(ids.extraProblem).some(n => n.tag === 'button' && n.textContent.includes("Clear this car's price")), 'fixed.charge_price routes to #extraProblem');
    walk(ids.extraProblem).find(n => n.tag === 'button').onclick();
    must(!p.cars[0].fixed.charge_price, 'Clear this car price button clears fixed.charge_price');
    ids.result.replaceChildren(); p.stops[0].time = 'bad';
    await p.report(Object.assign(new Error('Bad stop time.'), { data: { field: 'stop_time', stop: 0, kind: 'input' } }), () => {});
    must(!ids.extraProblem.hidden && walk(ids.extraProblem).some(n => n.tag === 'button' && n.textContent.includes('Clear stop time')), 'pre-result stop_time routes to #extraProblem');
    walk(ids.extraProblem).find(n => n.tag === 'button').onclick();
    must(!p.stops[0].time, 'Clear stop time clears s.time');
    // #addPrice unmarks on click
    p.ownPrices.splice(0);
    await p.report(Object.assign(new Error('Bad price.'), { data: { field: 'price', kind: 'input' } }), () => {});
    must(ids.addPrice.attrs['aria-invalid'] === 'true', 'marks addPrice when no price rows exist');
    ids.addPrice.onclick();
    must(!ids.addPrice.attrs['aria-invalid'] && ids.status.className !== 'error', 'clicking addPrice clears its error mark');
    p.ownPrices.splice(0);
    // multiple unanswered prices only emit one role="alert"
    await p.report(Object.assign(new Error('No prices'), { data: { needs_price: true, places: [{ country: 'JP', unit: 'L', currency: 'JPY', fuel: 'gasoline' }, { country: 'DE', unit: 'L', currency: 'EUR', fuel: 'gasoline' }] } }), () => {});
    must(walk(ids.ownPrices).filter(n => n.className === 'problem' && n.attrs.role === 'alert').length === 1, 'only first unanswered price has role=alert');
    must(walk(ids.ownPrices).filter(n => n.className === 'problem').length === 2, 'both unanswered prices still show messages');
    p.ownPrices.splice(0);
    // redo() preserves newly entered own-tolls when form stops were edited while stale, restores focus, and preserves change on NeedsPrice
    await p.estimate(); await settle();
    to.keyIn('Nagoya');
    const tollsIn = inResult('own-tolls'); tollsIn.value = '19'; tollsIn.onchange(); await settle();
    must(bodies.at(-1).tolls === '19' && document.focused === inResult('own-tolls'), 'redo preserves just-entered tolls on moved route and restores focus');
    p.askPrice('JP', '', undefined);
    must(ids.status.textContent.includes('Enter your price below, then press'), 'askPrice shows status hint when result is visible');
    p.ownPrices.splice(0);
    failNext = said.price;
    const fillWhere = inResult('fill-where'); fillWhere.value = '100km'; fillWhere.onkeydown({ key: 'Enter', preventDefault(){} }); await settle();
    must(p.planned.length === 1 && p.planned[0].where === '100km' && !ids.stale.hidden, 'redo keeps planned fill-up when NeedsPrice is returned');
    p.planned.splice(0); p.ownPrices.splice(0);
    failNext = null; console.log('problems ok'); process.exit(0);
  }
  if (whole) {
    const settle = async () => { for (let i = 0; i < 6; i++) await wait(); }, texts = () => p.stops.map(s => s.input.value).join(), button = (box, has) => { const b = walk(box).find(n => n.tag === 'button' && n.text().includes(has)); must(b, 'no button ' + has); return b; };
    document.head.children.find(n => n.tag === 'script').onload();
    // a list of stops: straight in when there are none yet, else it asks; Undo brings the old ones back
    opened = { kind: 'stops', notes: [], trip: { stops: [{ place: 'A' }, { place: 'B', at: '44.5,-72.25', time: '2h' }, { place: 'C' }] } };
    await p.readFile('list.csv', new TextEncoder().encode('Place\nA\n')); await settle();
    must(texts() === 'A,B,C' && p.stops[1].place.lat === 44.5 && p.stops[1].time === '2h' && onMap.pins.length === 1, 'the stops are listed: ' + texts());
    must(sentFile.name === 'list.csv' && sentFile.text === 'Place\nA\n', 'the text is sent');
    await p.readFile('list.csv', new Uint8Array([0x4d, 0xfc, 0x6e])); must(sentFile.text === 'Mün', 'old encodings are read'); must(texts() === 'A,B,C', 'asks first');
    button(ids.notice, 'Add after').onclick(); await settle(); must(texts() === 'A,B,C,A,B,C' && ids.stops.children.length === 6, 'added: ' + texts());
    button(ids.notice, 'Undo').onclick(); await settle(); must(texts() === 'A,B,C' && p.stops[1].time === '2h', 'undone: ' + texts());
    // moving stops, by keyboard and by dragging (smooth pointer-following drag, threshold, hysteresis, cancel, swapStops)
    const rows = () => ids.stops.children.map(r => p.stops.find(s => s.row === r).input.value).join(), [a, b, c] = p.stops;
    must(ids.swapStops.hidden, 'swapStops is hidden when there are 3 stops');
    a.handle.fire('keydown', { key: 'ArrowUp' }); must(texts() === 'A,B,C', 'the first can go no higher');
    a.handle.fire('keydown', { key: 'ArrowDown' }); must(texts() === 'B,A,C' && rows() === texts() && b.num.textContent === '1' && b.input.placeholder.startsWith('Start'), 'the arrow keys move a stop: ' + rows());
    for (const s of p.stops) s.row.getBoundingClientRect = () => ({ top: ids.stops.children.indexOf(s.row) * 40, height: 40 });
    // <5px jitter does NOT activate drag or call changed()
    p.keepPlan = true;
    let editsBefore = p.edits, staleBefore = p.stale;
    c.handle.fire('pointerdown', { clientY: 100 });
    document.on.pointermove({ clientY: 103 });
    document.on.pointermove({ clientY: 96 });
    must(c.row.className === 'stop' && !document.body.classList.contains('dragging-stop') && !c.row.style.transform && document.focused === c.handle, '<5px jitter does not enter drag mode');
    document.on.pointerup();
    must(texts() === 'B,A,C' && p.edits === editsBefore && p.keepPlan === true && p.stale === staleBefore && !document.on.pointermove, '<5px click leaves order and state untouched');
    // dragging past midpoints jumps 2+ rows cleanly, slides siblings, and commits once on pointerup
    c.handle.fire('pointerdown', { clientY: 100 });
    document.on.pointermove({ clientY: 70 });
    must(c.row.className === 'stop dragging' && document.body.classList.contains('dragging-stop') && c.row.style.transform === 'translate3d(0, -30px, 0)' && texts() === 'B,A,C' && p.edits === editsBefore, 'drag activates smoothly without mutating DOM mid-drag');
    document.on.pointermove({ clientY: 5 });      // crosses row 1 mid (60-6=54) and row 0 mid (20-6=14) in one move
    must(b.row.style.transform === 'translate3d(0, 40px, 0)' && a.row.style.transform === 'translate3d(0, 40px, 0)' && texts() === 'B,A,C' && p.edits === editsBefore, 'fast drag shifts 2+ siblings smoothly before commit');
    document.on.pointerup();
    must(texts() === 'C,B,A' && rows() === texts() && !document.on.pointermove && !document.body.classList.contains('dragging-stop') && p.stops.every(s => s.row.className === 'stop' && !s.row.style.transform) && p.edits === editsBefore + 1 && p.keepPlan === false && ids.status.textContent === 'Moved to place 1 of 3.', 'commits once on pointerup and clears transforms: ' + rows());
    // drag C back down across 2 rows in one jump
    c.handle.fire('pointerdown', { clientY: 20 });
    document.on.pointermove({ clientY: 300 });
    document.on.pointerup();
    must(texts() === 'B,A,C' && rows() === texts() && !document.on.pointermove && c.row.className === 'stop', 'and back down across 2 rows: ' + rows());
    // unequal row heights (72px vs 40px) do NOT oscillate across repeated moves at boundary, and Escape cancels cleanly
    const heights = new Map([[b.row, { top: 0, height: 72 }], [a.row, { top: 72, height: 40 }], [c.row, { top: 112, height: 40 }]]);
    for (const s of p.stops) s.row.getBoundingClientRect = () => heights.get(s.row);
    p.keepPlan = true; editsBefore = p.edits; staleBefore = p.stale;
    b.handle.fire('pointerdown', { clientY: 20 });
    document.on.pointermove({ clientY: 95 });      // within +6px hysteresis of row 1 mid (92)
    must(!a.row.style.transform || a.row.style.transform === 'translate3d(0, 0, 0)', '6px hysteresis prevents premature flip');
    document.on.pointermove({ clientY: 99 });      // past 92+6=98 -> slot 1
    must(a.row.style.transform === 'translate3d(0, -72px, 0)', 'shifts shorter sibling by tall dragged row height');
    for (const y of [96, 92, 90, 99, 92]) {
      document.on.pointermove({ clientY: y });
      must(a.row.style.transform === 'translate3d(0, -72px, 0)', 'unequal row heights do not oscillate at y=' + y);
    }
    document.on.keydown({ key: 'Escape' });
    must(texts() === 'B,A,C' && rows() === 'B,A,C' && p.edits === editsBefore && p.keepPlan === true && p.stale === staleBefore && !document.on.pointermove && !document.body.classList.contains('dragging-stop') && p.stops.every(s => s.row.className === 'stop' && !s.row.style.transform), 'Escape cancels drag cleanly with state untouched');
    // pointercancel cancels cleanly with order & state untouched
    c.handle.fire('pointerdown', { clientY: 130 });
    document.on.pointermove({ clientY: 10 });
    must(b.row.style.transform === 'translate3d(0, 40px, 0)' && a.row.style.transform === 'translate3d(0, 40px, 0)', 'siblings shifted before pointercancel');
    document.on.pointercancel();
    must(texts() === 'B,A,C' && rows() === 'B,A,C' && p.edits === editsBefore && p.keepPlan === true && p.stale === staleBefore && !document.on.pointermove && !document.body.classList.contains('dragging-stop') && p.stops.every(s => s.row.className === 'stop' && !s.row.style.transform), 'pointercancel leaves order and state untouched');
    // dropping back on original slot leaves order & state untouched
    c.handle.fire('pointerdown', { clientY: 130 });
    document.on.pointermove({ clientY: 10 });
    document.on.pointermove({ clientY: 150 });
    document.on.pointerup();
    must(texts() === 'B,A,C' && rows() === 'B,A,C' && p.edits === editsBefore && p.keepPlan === true && p.stale === staleBefore && !document.on.pointermove && p.stops.every(s => s.row.className === 'stop' && !s.row.style.transform), 'dropping on original slot leaves order and state untouched');
    // dragStop ignores secondary pointerId events and cleans up on lostpointercapture
    c.handle.fire('pointerdown', { clientY: 130, pointerId: 1 });
    document.on.pointermove({ clientY: 100, pointerId: 1 });
    must(c.row.className === 'stop dragging' && c.row.style.transform === 'translate3d(0, -30px, 0)', 'primary pointerId activates drag');
    document.on.pointermove({ clientY: 5, pointerId: 2 });
    document.on.pointerup({ pointerId: 2 });
    document.on.pointercancel({ pointerId: 2 });
    must(c.row.className === 'stop dragging' && document.body.classList.contains('dragging-stop') && c.row.style.transform === 'translate3d(0, -30px, 0)' && texts() === 'B,A,C', 'secondary pointerId move/up/cancel ignored during drag');
    c.handle.fire('lostpointercapture', { pointerId: 2 });
    must(c.row.className === 'stop dragging' && document.body.classList.contains('dragging-stop'), 'secondary pointerId lostpointercapture ignored');
    c.handle.fire('lostpointercapture', { pointerId: 1 });
    must(texts() === 'B,A,C' && !document.on.pointermove && !document.body.classList.contains('dragging-stop') && p.stops.every(s => s.row.className === 'stop' && !s.row.style.transform), 'primary pointerId lostpointercapture cancels drag cleanly');
    p.keepPlan = false;
    // a whole trip: every setting lands in its field, and what has none is kept and sent
    opened = JSON.parse(fs.readFileSync(answers[2]));
    await p.readFile('trip.toml', new TextEncoder().encode('x')); await settle();
    must(texts() === 'Boston, MA,Hartford, CT,New York, NY' && ids.round_trip.checked && !ids.ferries.checked && ids.depart.value === '2030-01-04T17:00' && ids.temp_mode.value === 'enter' && ids.temp.value === '-5C', 'the trip is filled in');
    must(p.cars.length === 2 && ids.go.textContent === 'Compare 2 cars' && carMode === 'epa' && ids.variant.value === '100' && ids.adjust.value === '-8' && ids.tank.value === '47L', 'and its cars: ' + JSON.stringify(p.cars));
    must(p.extra.truck_height === '3.5m' && p.planned[0].where === 'Hartford, CT' && p.planned[0].amount === 'to 3/4' && ids.extra.text().includes('truck height 3.5m'), 'and the rest: ' + JSON.stringify(p.extra));
    // prices by country: read as written, changed and added in the form
    must(p.priceOptions().price_for.join() === 'US-MA=3.49,CA=1.65 CAD/L', 'the prices are read: ' + p.priceOptions().price_for);
    ids.addPrice.onclick(); const added = ids.ownPrices.children.at(-1), [place] = walk(added).filter(n => n.tag === 'select');
    place.value = 'DE'; place.onchange();
    const made = walk(ids.ownPrices.children.at(-1)), box = made.find(n => n.tag === 'input'), [newPlace, currency, unit] = made.filter(n => n.tag === 'select');
    must(document.focused === newPlace, 'changing price country restores focus to country select');
    must(currency.value === 'EUR' && unit.value === 'L', 'a country brings its currency and unit: ' + currency.value + unit.value);
    must(p.priceOptions().price_for.length === 2, 'one without an amount is not sent');
    box.value = '0.59'; box.oninput(); unit.value = 'fast'; unit.onchange();
    must(p.priceOptions().charge_price_for.join() === 'DE=0.59 EUR/kWh', 'charging has its own price: ' + JSON.stringify(p.priceOptions()));
    // stateFrom preserves top-level tank when file has no cars, and powerOf classifies inactive EV/PHEV kinds
    const noCarsState = p.stateFrom({ stops: [{ place: 'A' }, { place: 'B' }], tank: '60L' });
    must(noCarsState.carDefaults && noCarsState.carDefaults.tank === '60L', 'stateFrom keeps top-level tank without cars');
    must(p.powerOf({ mode: 'epa', kind: 'EV' }) === 'EV' && p.powerOf({ mode: 'epa', kind: 'PHEV' }) === 'plug', 'powerOf reads EV and PHEV kinds');
    // accessibility: icon buttons have aria-label, tables have thead/th scope=col
    must(p.stops[0].pin.attrs['aria-label'] && p.stops[0].remove.attrs['aria-label'], 'stop icon buttons have aria-label');
    // comparing
    ids.form.onsubmit({ preventDefault(){} }); await settle(); await settle();
    must(ids.status.textContent === '' && compareBody.cars.length === 2 && compareBody.cars[0].id === '100' && compareBody.cars[0].adjust === '-8' && compareBody.cars[1].kwh100km === 17 && compareBody.truck_height === '3.5m' && compareBody.stop_time.join() === '2=45min' && compareBody.price_for.length === 2 && ids.page.className === '', 'both cars are sent: ' + JSON.stringify(compareBody) + ids.status.textContent);
    must(walk(ids.result).some(n => n.tag === 'thead') && walk(ids.result).some(n => n.tag === 'th' && n.attrs.scope === 'col'), 'result table uses thead and th scope=col');
    console.log(ids.result.text()); console.log('-----');
    button(ids.result, 'Full estimate').onclick(); await settle(); await settle();
    must(bodies.length === 1 && bodies[0].vehicle_id === '100' && bodies[0].fill.join() === 'Hartford, CT=to 3/4' && ids.result.text().includes('What drives the cost'), 'one car in full: ' + JSON.stringify(bodies) + ids.status.textContent);
    must(document.focused && document.focused.id === 'back-compare', 'Full estimate moves focus to Back to the comparison');
    button(ids.result, 'Back to the comparison').onclick();
    const hasCompareGeom = Boolean(p.compared && p.compared.geometry && p.compared.geometry.length);
    must(ids.result.text().includes('2 cars on the same trip') && ids.stale.hidden && (hasCompareGeom ? onMap.lines.some(x => x.pts) && !onMap.lines.some(x => x.click) : !onMap.lines.length), 'and back, still up to date and map matches comparison');
    must(document.focused && document.focused.id === 'full-car-0', 'Back to comparison restores focus to Full estimate button');
    // change the form, re-run Full estimate (which clears stale for the single car), then go back: the old comparison must be marked out of date
    ids.max_speed.keyIn('55mph');
    button(ids.result, 'Full estimate').onclick(); await settle(); await settle();
    must(ids.stale.hidden, 'single-car estimate matches the edited form');
    must(p.usualUnit('DE') === 'L', 'usualUnit returns L when viewing Full estimate of gas car in comparison');
    // usualUnit detects EV when viewing Full estimate of an EV inside a comparison
    button(ids.result, 'Back to the comparison').onclick();
    const origTankUnit = queue[0].tank.unit;
    queue[0].tank.unit = 'kWh';
    walk(ids.result).find(n => n.id === 'full-car-1').onclick(); await settle(); await settle();
    must(p.usualUnit('DE') === 'kWh', 'usualUnit detects EV when viewing Full estimate of an EV inside a comparison');
    queue[0].tank.unit = origTankUnit;
    p.cars[1].year = '2020'; const makesBefore = asked.filter(x => x.startsWith('/api/makes')).length;
    await p.showCar(1);
    must(asked.filter(x => x.startsWith('/api/makes')).length === makesBefore, 'showCar does not fetch EPA makes in manual mode');
    await p.showCar(0);
    button(ids.result, 'Back to the comparison').onclick();
    must(ids.result.text().includes('2 cars on the same trip') && !ids.stale.hidden && ids.result.className === 'card old', 'old comparison is marked out of date');
    ids.max_speed.keyIn('');
    // compareCars clears stale route tolls when stops move, and derives planRoute from stop_points even if stops change in flight
    const savedStop2Place = p.stops[2].place;
    p.prefs.own.tolls = '25';
    p.stops[2].input.keyIn('Philadelphia, PA');
    await p.compareCars(); await settle();
    must(!p.prefs.own.tolls && ids.status.textContent.includes('route changed'), 'compareCars clears stale route tolls on moved route');
    hang = 'wait';
    const inFlightCmp = p.compareCars(); await settle();
    p.stops[2].input.keyIn('Chicago, IL');
    release(); await inFlightCmp; hang = false;
    p.prefs.own.tolls = '30';
    await p.compareCars(); await settle();
    must(!p.prefs.own.tolls && ids.status.textContent.includes('route changed'), 'compareCars planRoute uses estimated stop_points, not in-flight edited stop');
    // renderCompare fixes: distance-only round-trip header, no double space on empty grade, allBat shows trip economy
    const cmpCheck = JSON.parse(JSON.stringify(p.compared));
    cmpCheck.router = null; cmpCheck.round_trip = true; cmpCheck.stops = ['Berlin'];
    cmpCheck.cars[0].battery_kwh = 9; cmpCheck.cars[0].energy = { amount: 0, unit: 'gal' };
    cmpCheck.cars[0].economy = { rated: 25, value: 27.5, unit: 'kWh/100 mi', source: 'EPA' };
    cmpCheck.cars[0].prices = [{ amount: 0.25, currency: 'USD', unit: 'kWh', grade: '', source: 'EIA' }];
    p.renderCompare(cmpCheck);
    const cmpText = ids.result.text();
    must(!cmpText.includes('Berlin → Berlin') && cmpText.includes('27.5 on this trip (no fuel used)') && !cmpText.includes('/kWh  (EIA)'), 'renderCompare fixes distance-only round trip, allBat value, and empty grade spacing: ' + cmpText);
    // output checks: factorsSection null cost lead & (0.00) suppression & CO2e tag, Cost tile traffic range with tolls, 100%-battery PHEV, road charges US units, EV regional table
    const sample = JSON.parse(fs.readFileSync(answers[0]));
    sample.factors = { cost: null, co2: 'grid', rows: [
      { id: 'grid', name: 'Electricity supply', rarity: 'usual', cost_share: 0, cost_change: 0, co2_share: -0.4, value: 'clean', usual: 'avg' },
      { id: 'tiny', name: 'Tiny price', rarity: 'usual', cost_share: 0.01, cost_change: 0.001, co2_share: 0, value: 'x', usual: 'y' }
    ], small: [] };
    sample.total_cost = sample.cost.estimate + 10;
    sample.cost.low = sample.cost.estimate - 2; sample.cost.high = sample.cost.estimate + 3;
    sample.extras = [{ name: 'tolls', amount: 10, detail: 'your figure' }];
    sample.road_charges = [{ name: 'RUC', amount: 76, currency: 'NZD', display_cost: 45, per_1000_km: 76, as_of: '2026' }];
    sample.units = 'us';
    sample.conditions.trailer = { type: 'camper', weight_kg: 1000 };
    sample.conditions.warmup_fuel = 0.1; sample.conditions.warmup_share = 0.002;
    sample.effects = { hills_known: false, rows: [] };
    sample.emissions.grids = [{ where: 'US-MA', g_per_kwh: 280, what: 'state' }, { where: 'US-NY', g_per_kwh: 220, what: 'state' }];
    sample.speed_bands = [{ label: 'Highway', distance: 20, energy: 0, kwh: 8 }];
    sample.plug_in = { distance: 20, kwh: 8, battery_kwh: 10, start_share: 1, cost: 2, price: 0.25, source: 'home' };
    sample.energy = { amount: 0, unit: 'gal' };
    sample.tank.range = null;
    p.render(sample);
    const renderedText = ids.result.text();
    must(renderedText.includes('Electricity supply matters most for CO₂e.'), 'factors lead handles null cost: ' + renderedText);
    must(!renderedText.includes('$0.00') && renderedText.includes('CO₂e'), 'factors suppresses +$0.00 and labels CO2e-only factor');
    must(renderedText.includes('all on the battery') && renderedText.includes('no fuel burned') && renderedText.includes('none from the car') && renderedText.includes('US-MA 280 g/kWh'), '100%-battery PHEV uses electric CO2 wording and shows grids');
    must(renderedText.includes('little effect on energy use') && renderedText.includes('Energy economy') && renderedText.includes('8 kWh') && !renderedText.includes('distance, car, effects, CO₂, range'), '100%-battery PHEV fixes Effects, Speeds, Energy economy, and Trip details summary');
    must(walk(ids.result).find(n => n.id === 'own-grid_co2').placeholder.includes('US-MA 280, US-NY 220'), 'multi-grid own-grid_co2 placeholder labels regions');
    must(renderedText.includes('per 1,000 mi') && renderedText.includes('NZ'), 'road charges formats US distance unit and converted display amount');
    must(renderedText.includes('2,205 lb'), 'trailer weight shown in US units');
    must(renderedText.includes('Charging by country / state'), '100%-battery PHEV regional table title');
    // mixed PHEV: battery_cost folded into regions[0].cost by trip.py must NOT be double-counted
    const mixedPhev = JSON.parse(JSON.stringify(sample));
    mixedPhev.energy = { amount: 5, unit: 'gal' };
    mixedPhev.cost.estimate = 18.62;
    mixedPhev.plug_in = { distance: 20, kwh: 8, battery_kwh: 10, start_share: 1, cost: 1.86, price: 0.233, source: 'home' };
    mixedPhev.speed_bands = [{ label: 'Highway', distance: 200, energy: 5, kwh: 8 }];
    mixedPhev.regions = [{ country: 'US', region: 'MA', distance: 200, energy: 5, kwh: 8, battery_cost: 1.86, charging_kwh: 0, charging_premium: 0,
      grade_name: 'Regular', price: { amount: 3.352, currency: 'USD', unit: 'gal', source: 'EIA', as_of: '2026' }, cost: 18.62 }];
    p.render(mixedPhev);
    const mixedText = ids.result.text();
    must(mixedText.includes('Fuel and charging by country / state') && mixedText.includes('$16.76') && mixedText.includes('$1.86') && mixedText.includes('on fuel') && mixedText.includes('US-MA 280 g/kWh') && mixedText.includes('5 gal + 8 kWh') && !mixedText.includes('(0%)'), 'mixed PHEV separates fuel and battery cost, shows grids, speed kWh, and omits (0%) warmup: ' + mixedText);
    // PHEV with kwh == 0 hides own-grid_co2 input
    const emptyPhev = JSON.parse(JSON.stringify(mixedPhev));
    emptyPhev.plug_in = { distance: 0, kwh: 0, battery_kwh: 10, start_share: 0, cost: 0, price: 0.233, source: 'home' };
    p.render(emptyPhev);
    must(!walk(ids.result).find(n => n.id === 'own-grid_co2'), 'PHEV with kwh == 0 hides own-grid_co2');
    // EV with public fast charging: charging_premium folded into regions[0].cost is split cleanly into home + extra row
    const evFast = JSON.parse(JSON.stringify(sample));
    evFast.plug_in = null;
    evFast.energy = { amount: 60, unit: 'kWh' };
    evFast.tank.unit = 'kWh';
    evFast.tank.rated_capacity = 75; evFast.tank.capacity = 67.5;
    evFast.cost.estimate = 20.0;
    evFast.charging = { minutes: 20, stop_minutes: 5, car_kw: 150, car_kw_source: 'car', total_s: 15000, premium: 8.0, price_sources: ['FastNet'] };
    evFast.fills = [{ country: 'US', where: '100 mi', at: 'Charger', bought: 30, suggested: true, minutes: 20, charger_kw: 150, charger_kw_source: 'map', level_before_share: 0.2, level_after_share: 0.8 }];
    evFast.regions = [{ country: 'US', region: 'MA', distance: 200, energy: 60, kwh: 0, battery_cost: 0, charging_kwh: 30, charging_premium: 8.0,
      grade_name: null, price: { amount: 0.2, currency: 'USD', unit: 'kWh', source: 'EIA', as_of: '2026' }, cost: 20.0 }];
    p.render(evFast);
    const evText = ids.result.text();
    must(evText.includes('Charging by country / state') && evText.includes('Public fast charging (extra)') && evText.includes('$12.00') && evText.includes('$8.00') && evText.includes('for the stop ') && evText.includes('usable of 75 kWh') && evText.includes('start ') && evText.includes('100%'), 'EV fast charging splits home and extra cleanly with usable capacity and start %: ' + evText);
    // distance-only EV/PHEV renders own-grid_co2 so clicking "Enter it" on a grid_co2 note works; distance-only gas omits #sec-own
    const distEv = JSON.parse(JSON.stringify(evFast));
    distEv.router = null; distEv.attention = [{ text: 'No electricity emissions data for ZZ.', field: 'grid_co2', retry: false, place: 'ZZ' }];
    p.render(distEv);
    must(walk(ids.result).find(n => n.id === 'own-grid_co2') && !walk(ids.result).find(n => n.id === 'own-tolls'), 'distance-only EV renders own-grid_co2 without tolls');
    document.focused = null;
    walk(ids.result).find(n => n.tag === 'button' && n.textContent === 'Enter it').onclick();
    must(document.focused && document.focused.id === 'own-grid_co2' && walk(ids.result).find(n => n.id === 'sec-own').open, 'Enter it on distance-only grid_co2 opens #sec-own and focuses #own-grid_co2');
    const distGas = JSON.parse(JSON.stringify(sample));
    distGas.router = null; distGas.plug_in = null; distGas.tank.unit = 'gal'; distGas.energy = { amount: 5, unit: 'gal' };
    p.render(distGas);
    must(!walk(ids.result).find(n => n.id === 'sec-own'), 'distance-only gas omits #sec-own');
    // initial async toggle event on default-open <details> must not permanently lock opened[key] = true (both section() and keepDetails())
    const withStopsAndGrade = JSON.parse(JSON.stringify(evFast));
    withStopsAndGrade.grades = [{ country: 'DE', home: 'US', rows: [{ id: 'DE-E10', name: 'E10', octane: '95 RON', blend: 'E10', fits: true, advice: 'ok', chosen: true }] }];
    p.render(withStopsAndGrade);
    const stopsSec = walk(ids.result).find(n => n.id === 'sec-stops');
    const gradeDet = walk(ids.result).find(n => n.tag === 'details' && n.className === 'grades' && n.children[0] && n.children[0].id === 'grade-DE-summary');
    must(stopsSec && stopsSec.open && gradeDet && gradeDet.open, 'sec-stops and away grade-DE default open');
    stopsSec.fire('toggle'); gradeDet.fire('toggle');      // simulates browser async toggle after d.open = true on creation
    const withoutStopsAtHome = JSON.parse(JSON.stringify(evFast));
    withoutStopsAtHome.fills = [];
    withoutStopsAtHome.grades = [{ country: 'DE', home: 'DE', rows: [{ id: 'DE-E10', name: 'E10', octane: '95 RON', blend: 'E10', fits: true, advice: 'ok', chosen: true }] }];
    p.render(withoutStopsAtHome);
    const stopsSecAfter = walk(ids.result).find(n => n.id === 'sec-stops');
    const gradeDetAfter = walk(ids.result).find(n => n.tag === 'details' && n.className === 'grades' && n.children[0] && n.children[0].id === 'grade-DE-summary');
    must(!stopsSecAfter.open && !gradeDetAfter.open, 'initial async toggle does not lock default-open section/keepDetails open on later trip');
    // an actual user toggle (d.open changed) DOES persist across re-renders
    stopsSecAfter.open = true; stopsSecAfter.fire('toggle');
    p.render(withoutStopsAtHome);
    must(walk(ids.result).find(n => n.id === 'sec-stops').open, 'user toggle persists across re-renders');
    walk(ids.result).find(n => n.id === 'sec-stops').open = false; walk(ids.result).find(n => n.id === 'sec-stops').fire('toggle');
    // CSS cascade & contrast guards: responsive/touch media rules follow base rules, and #result.old avoids opacity dimming
    const css = html.split('<style>')[1].split('</style>')[0];
    const baseStopHint = css.indexOf('.stop .hint { margin-left: 46px; }');
    const baseHandle = css.indexOf('.handle {');
    const baseMenuDiv = css.indexOf('.menu > div { position: absolute');
    const media480 = css.indexOf('@media (max-width: 480px)');
    const mediaCoarse = css.indexOf('@media (pointer: coarse)');
    must(media480 > baseStopHint && media480 > baseMenuDiv && mediaCoarse > baseHandle, 'responsive/touch @media overrides appear after base rules');
    must(!css.includes('#result.old > * { opacity:'), '#result.old avoids low-contrast opacity dimming');
    // saveMenu closes on focusout outside menu, flips cleanly when right-aligned menu would clip left, and saveTrip restores focus to summary
    const saveSum = new Node('summary'); ids.saveMenu.append(saveSum);
    let flipped = false;
    ids.saveMenu.classList = { add(c){ if (c === 'flip') flipped = true; }, remove(c){ if (c === 'flip') flipped = false; } };
    ids.saveMenu.getBoundingClientRect = () => ({ left: 16, right: 96, width: 80 });
    ids.saveAs.getBoundingClientRect = () => ({ left: -14, right: 96, width: 110 });
    ids.saveMenu.open = true; ids.saveMenu.fire('toggle');
    must(flipped, 'saveMenu adds .flip when dropdown would clip left edge');
    ids.saveAs.getBoundingClientRect = () => ({ left: 260, right: 370, width: 110 });
    ids.saveMenu.fire('toggle');
    must(!flipped, 'saveMenu removes .flip when right-aligned dropdown fits');
    ids.saveMenu.fire('focusout', { relatedTarget: ids.open });
    must(!ids.saveMenu.open, 'saveMenu closes on focusout outside menu');
    // restore real compare view and stops before save/remove/undo assertions
    p.stops[2].input.value = 'New York, NY'; p.stops[2].place = savedStop2Place;
    p.renderCompare(p.compared);
    globalThis.URL.createObjectURL = () => 'blob:x'; globalThis.URL.revokeObjectURL = () => {}; Node.prototype.click = function(){ this.clicked = true; };
    await p.saveTrip('yaml'); must(exported.format === 'yaml' && exported.names[1].startsWith('Hartford') && exported.trip.vehicle_id === '100' && exported.cars.length === 1, 'saved: ' + JSON.stringify(exported));
    must(document.focused === saveSum, 'saveTrip restores focus to saveMenu summary');
    // partial trip-file import resets stops and cars cleanly
    const distOnly = p.stateFrom({ distance: '300km' });
    await p.apply(distOnly);
    must(p.stops.length === 2 && !p.stops[0].input.value && !p.stops[1].input.value && p.cars.length === 1, 'distance-only car-less trip file resets stops and cars');
    // swapStops swaps 2-stop trip, announces status, and hides when a 3rd stop is added
    must(!ids.swapStops.hidden, 'swapStops is visible for 2-stop trip');
    p.stops[0].input.value = 'Paris'; p.stops[1].input.value = 'Lyon';
    const swapEdits = p.edits;
    ids.swapStops.onclick();
    must(texts() === 'Lyon,Paris' && rows() === 'Lyon,Paris' && p.edits === swapEdits + 1 && ids.status.textContent === 'Swapped start and destination.', 'swapStops swaps start and destination: ' + texts());
    ids.addStop.onclick();
    must(p.stops.length === 3 && ids.swapStops.hidden, 'swapStops hides when a 3rd stop is added');
    p.stops[1].remove.onclick();
    must(p.stops.length === 2 && !ids.swapStops.hidden, 'swapStops reappears when back to 2 stops');
    // restore trip via Undo before testing car removal + auto-save
    button(ids.notice, 'Undo').onclick(); await settle();
    await p.readFile('trip.toml', new TextEncoder().encode('x')); await settle();
    button(ids.cars, '×').onclick(); await settle(); must(p.cars.length === 1 && ids.go.textContent === 'Estimate' && carMode === 'manual' && ids.cons.value === '17', 'a car can be removed');
    // auto-save persists preferences after debounce without needing estimate()
    delete stored['drivewell.form.v1'];
    ids.currency.value = 'EUR'; ids.currency.fire('change');
    await new Promise(r => setTimeout(r, 340));
    must(stored['drivewell.form.v1'] && JSON.parse(stored['drivewell.form.v1']).currency === 'EUR', 'auto-save persists edited preferences to localStorage');
    // standalone single-car estimate clears stale compared
    await p.estimate(); await settle(); must(p.compared === null, 'standalone estimate clears stale compared');
    button(ids.notice, 'Undo').onclick(); await settle(); must(p.cars.length === 1 && texts() === 'B,A,C', 'opening the trip can be undone: ' + texts());
    // ---- Web UI regression checks: Metric Defaults, Copy, Granular Prices, Demos, (?) Popovers, Maps/Nav, Explore (7 tabs + SVG audit), 2-Panel Road Trips (6 themes, Driving/Cycling, special_links) ----
    // 0. Metric defaults on fresh load, zero em dashes, Estimate & Cancel inside #form, plain honest copy audit
    must(!html.includes('\u2014'), 'index.html contains zero em dashes (U+2014)');
    must(html.includes('value="metric" selected') && html.includes('value="l100km" selected'), 'HTML selects default #units to metric and #consUnit/#realUnit to l100km');
    must(ids.units.value === 'metric' && ids.consUnit.value === 'l100km' && ids.realUnit.value === 'l100km', 'fresh load defaults #units=metric, #consUnit=l100km, #realUnit=l100km');
    must(ids.labUnitMetric.classList.contains('on') && ids.rtUnitMetric.classList.contains('on'), 'Explore and Road Trips unit toggles default to metric on fresh load');
    must(p.usualUnit('') === 'L', 'usualUnit defaults to L (per litre) even under en-US navigator.language');
    must(html.includes('110kmh or 65mph') && html.includes('660km or 412mi') && html.includes('55L, 75kWh') && html.includes('1600kg, 3500lb') && html.includes('-5C or 20F'), 'form placeholders put metric units first');
    must(css.includes('.own .row > .own-cur { flex: 0 1 82px; }') && css.includes('.own .row > .own-unit { flex: 1.5 1 140px; }'), 'own-prices flex gives Currency 82px and Per 140px');
    must(ids.go.closest('form') === ids.form && ids.stop.closest('form') === ids.form, '#go and #stop are inside #form');
    must(ids.go.closest('header') === null && ids.stop.closest('header') === null, '#go and #stop are not in <header>');
    must(!html.includes('Iconic Road Trips') && !html.includes('hand-curated') && !html.includes('Drive Well Lab') && !html.includes('Epic (8+ days)') && !html.includes('offline and instant'), 'copy audit removed hype words from index.html');
    // 0a. Semantic <h1>, aria-controls, dark-mode .rt-pin contrast, modal scrim backdrop, metric-first #preset labels, safeUrl() unit checks
    must(html.includes('<h1 class="brand-wrap"><button type="button" class="brand" id="navHome"'), 'brand wordmark uses semantic <h1 class="brand-wrap">');
    must(html.includes('id="pasteLinkBtn" aria-expanded="false" aria-controls="pasteLinkBox"') && html.includes('id="browse" aria-expanded="false" aria-controls="carMenus"') && html.includes('id="pillWeather" aria-expanded="false" aria-controls="drivingBox"') && html.includes('id="pillHills" aria-expanded="false" aria-controls="drivingBox"'), 'disclosure triggers declare aria-controls');
    must(css.includes('.rt-mode-btn.on, .rt-pin { color: #10131a; }') && css.includes('#infoPop::backdrop { background: rgba(0,0,0,.35); }') && !/#infoPop::backdrop[^}]*pointer-events/.test(css), 'dark-mode .rt-pin uses #10131a ink and #infoPop::backdrop omits ineffective pointer-events');
    must(ids.preset.children.some(o => o.value === 'camper-van' && o.textContent.includes('14.7 L/100 km · 16 MPG')), '#preset options show metric-first L/100 km · MPG dual units');
    must(p.safeUrl('https://example.com/a?b=1') === 'https://example.com/a?b=1' && p.safeUrl('  http://example.com  ') === 'http://example.com', 'safeUrl allows http and https URLs');
    must(p.safeUrl('javascript:alert(1)') === null && p.safeUrl('JAVASCRIPT:alert(1)') === null && p.safeUrl('data:text/html,<script>alert(1)</script>') === null && p.safeUrl('vbscript:msgbox(1)') === null && p.safeUrl('') === null && p.safeUrl(null) === null, 'safeUrl blocks javascript:, data:, vbscript:, and empty/non-string URLs');
    // 0b. Granular state/province pricing (#addStatePrice + readable state names + #routeStates quick-pick chips)
    const pricesBeforeState = p.ownPrices.length;
    ids.addStatePrice.onclick();
    must(p.ownPrices.length === pricesBeforeState + 1, '#addStatePrice appends a new price row');
    const stRow = p.ownPrices.at(-1);
    must(stRow.where === 'US' && stRow.regionSelect && document.focused === stRow.regionSelect, '#addStatePrice pre-selects country with states and focuses state dropdown');
    must(stRow.regionSelect.children.some(o => o.value === 'CO' && o.textContent === 'Colorado (CO)'), 'state dropdown shows readable state name Colorado (CO)');
    p.ownPrices.splice(pricesBeforeState);
    // 1. Blank-state demo strip & Examples menu + loading a demo snapshot
    must(!ids.demoMenu.hidden && walk(ids.demoMenuList).some(n => n.className === 'menu-group' && n.textContent === 'North America') && walk(ids.demoMenuList).some(n => n.text().includes('Cycling Marin Headlands')), 'demoMenu groups demos by region including Cycling Marin Headlands in North America');
    ids.page.className = 'blank';
    await p.apply(p.stateFrom({ stops: [] }));
    must(!ids.demoStrip.hidden && walk(ids.demoStrip).filter(n => n.className === 'demo-chip').length === 5 && walk(ids.demoStrip).some(n => n.id === 'moreDemos') && walk(ids.demoStrip).some(n => n.textContent === 'Cycling Marin Headlands'), 'blank-state demoStrip shows 5 featured chips (incl. Cycling Marin Headlands) and More...');
    p.stops[0].input.keyIn('Austin');
    must(ids.demoStrip.hidden, 'typing a stop hides demoStrip');
    p.stops[0].input.keyIn('');
    must(!ids.demoStrip.hidden, 'clearing stops restores demoStrip');
    walk(ids.demoStrip).find(n => n.className === 'demo-chip').onclick(); await settle();
    must(ids.demoStrip.hidden && ids.page.className === '' && p.activeDemo && p.activeDemo.id === 'us-ev', 'clicking demo loads snapshot and hides strip');
    must(walk(ids.result).some(n => n.id === 'demo-banner' && n.textContent.includes('Example snapshot (saved 2026-12-12)')), 'demo snapshot shows saved-on banner');
    must(walk(ids.saveAs).some(n => n.textContent === 'GPX') && walk(ids.saveAs).some(n => n.textContent === 'KML') && walk(ids.saveAs).some(n => n.textContent.includes('ICS')), 'saveMenu includes GPX/KML/ICS when single-car result exists');
    // activeDemo protects user's localStorage from demo edits and demo-injected ownPrices
    stored['drivewell.form.v1'] = JSON.stringify({ currency: 'EUR', ownPrices: [] });
    await p.loadDemo('middle-east'); await settle();
    ids.currency.value = 'CAD'; ids.currency.fire('change');
    await new Promise(r => setTimeout(r, 340));
    must(JSON.parse(stored['drivewell.form.v1']).currency === 'EUR', 'editing form while activeDemo is set does not overwrite localStorage');
    await p.estimate(); await settle();
    must(!p.activeDemo && JSON.parse(stored['drivewell.form.v1']).currency === 'CAD' && JSON.parse(stored['drivewell.form.v1']).ownPrices.length === 0, 'live estimate resumes saving without persisting demo-injected ownPrices');
    // compare-powertrains demo preserves demoBanner() across Full estimate -> Back to the comparison
    await p.loadDemo('compare-powertrains'); await settle();
    must(walk(ids.result).some(n => n.id === 'demo-banner'), 'compare demo shows demoBanner');
    button(ids.result, 'Full estimate').onclick(); await settle(); await settle();
    must(!walk(ids.result).some(n => n.id === 'demo-banner'), 'live Full estimate clears demoBanner');
    button(ids.result, 'Back to the comparison').onclick();
    must(walk(ids.result).some(n => n.id === 'demo-banner') && p.activeDemo && p.activeDemo.id === 'compare-powertrains', 'Back to comparison restores compare demoBanner');
    // 1b. Bicycle (human-powered): Car Search -> preset switch, hiding car-only fields, bike-marin-climb demo & Cyclist Fuel & Snacks card, compare row
    carMode = 'epa';
    const bikeSearch = ids.carSearch, bikeList = bikeSearch.parentElement.children[0];
    bikeSearch.focus(); bikeSearch.keyIn('bike'); await new Promise(r => setTimeout(r, 150)); await settle();
    must(!bikeList.hidden && bikeList.children.length === 1 && bikeList.children[0].text().includes('Bicycle'), 'searching "bike" suggests Bicycle preset');
    bikeList.children[0].onclick(); await settle();
    must(carMode === 'preset' && ids.preset.value === 'bicycle', 'picking Bicycle hit switches mode to preset=bicycle');
    must(ids.fuelBox.hidden && ids.towingWrap.hidden && ids.coldStartsBox.hidden && ids.realBox.hidden, 'selecting bicycle hides irrelevant car-only fields');
    must(ids.tankLabel.textContent.includes('Glycogen') && ids.weightLabel.textContent.includes('Rider + bike'), 'selecting bicycle adapts tank and weight labels');
    await p.loadDemo('bike-marin-climb'); await settle();
    must(carMode === 'preset' && ids.preset.value === 'bicycle' && p.usualUnit('US') === '100kcal' && p.activeDemo && p.activeDemo.id === 'bike-marin-climb', 'bike-marin-climb demo loads bicycle preset and defaults price unit to 100kcal');
    const bCard = walk(ids.result).find(n => n.id === 'bikeCard');
    const bText = ids.result.text();
    must(bCard && bCard.text().includes('Cycling fuel & snacks') && bCard.text().includes('~19.4') && bCard.text().includes('~20.4') && bCard.text().includes('~7.5') && bCard.text().includes('~3.1') && bCard.text().includes('Hills (gravity tax): +438 kcal'), 'bike-marin-climb renders .bike-card with Cycling fuel & snacks and Hills (gravity tax)');
    must(bCard.text().includes('VAM: 1,936 ft/h') && bCard.text().includes('Hydration: 2.6 L (3.5 × 750 mL)') && bCard.text().includes('Sodium: 2,080 mg') && bCard.text().includes('Fueling: 72 g/h · Dual-source glucose:fructose (60-90 g/h)') && bCard.text().includes('CO₂e saved vs. car: 11.8 kg'), 'Planner #bikeCard renders VAM, Hydration, Sodium, Fueling mix, and CO2e saved pills: ' + bCard.text());
    must(bText.includes('cyclist carbs') && bText.includes('2,038 kcal') && bText.includes('0 g tailpipe') && bText.includes('Snack & water stops') && !/\[object|undefined|NaN/.test(bText), 'bicycle result shows carbs, kcal, 0 g tailpipe, and Snack & water stops cleanly');
    const bikeOwnSummary = walk(ids.result).find(n => n.id === 'sec-own-summary');
    must(bikeOwnSummary && !bikeOwnSummary.text().includes('tolls'), 'bicycle #sec-own summary omits tolls: ' + (bikeOwnSummary && bikeOwnSummary.text()));
    const cmpWithBike = JSON.parse(fs.readFileSync(answers[1]));
    cmpWithBike.cars[1] = { ...cmpWithBike.cars[1], name: 'Bicycle (human-powered, carb-fueled)', vehicle_kind: 'bicycle', energy: { amount: 2038, unit: 'kcal' }, economy: { ...cmpWithBike.cars[1].economy, value: 51.3, unit: 'kcal/mi' }, stops: 1, charging: false, bike: { bananas: 19.4 } };
    p.renderCompare(cmpWithBike);
    must(ids.result.text().includes('2,038 kcal') && ids.result.text().includes('~19 bananas') && ids.result.text().includes('1 snack') && !/\[object|undefined|NaN/.test(ids.result.text()), 'renderCompare renders bicycle row with kcal, bananas, and snack stops cleanly');
    // 2. Maps & Navigation Share bar, + planned stops toggle, truncation note, PlugShare, Copy summary, GPX export
    const rich = JSON.parse(fs.readFileSync(answers[0]));
    rich.trip_id = 'tok-123';
    rich.tank.unit = 'kWh';
    rich.fills = [{ country: 'US', where: '120 mi', at: 'Supercharger', lat: 39.5, lon: -107.3, bought: 40, suggested: true, minutes: 22, charger_kw: 150, charger_kw_source: 'map', level_before_share: 0.2, level_after_share: 0.8 }];
    rich.links = {
      google_maps: { url: 'https://www.google.com/maps/dir/?api=1&origin=1,1&destination=2,2', waypoints: 0, truncated: false, note: null },
      google_maps_with_stops: { url: 'https://www.google.com/maps/dir/?api=1&origin=1,1&destination=2,2&waypoints=3,3', waypoints: 9, truncated: true, note: 'Google Maps links support up to 9 intermediate stops.' },
      apple_maps: { url: 'https://maps.apple.com/directions?source=1,1&destination=2,2', waypoints: 0, truncated: false, note: null },
      apple_maps_with_stops: { url: 'https://maps.apple.com/directions?source=1,1&destination=2,2&waypoint=3,3', waypoints: 1, truncated: false, note: null },
      waze: { url: 'https://waze.com/ul?ll=2,2&navigate=yes', stops: [{ label: 'Dest', url: 'https://waze.com/ul?ll=2,2&navigate=yes' }] },
      abrp: 'https://abetterrouteplanner.com/?destinations=%5B%5D',
      osm: 'https://www.openstreetmap.org/directions?from=1,1&to=2,2',
      plugshare: [{ label: 'Supercharger', url: 'https://www.plugshare.com/view/map?latitude=39.5&longitude=-107.3' }],
    };
    p.last = rich; p.render(rich);
    // Route states quick-pick chip row renders inside #moneyBox when result has state-level regions
    if (Array.isArray(rich.regions) && rich.regions.some(g => g.country === 'US' && g.region === 'MA')) {
      must(!ids.routeStates.hidden && walk(ids.routeStates).some(n => n.className.includes('route-state-chip') && n.textContent === 'Massachusetts'), 'routeStates renders readable quick-pick chip for Massachusetts');
      const maChip = walk(ids.routeStates).find(n => n.className.includes('route-state-chip') && n.textContent === 'Massachusetts');
      maChip.onclick();
      must(ids.moneyBox.open && p.ownPrices.some(x => x.where === 'US' && x.region === 'MA'), 'clicking route state chip opens moneyBox and adds US-MA price row');
      const maRow = p.ownPrices.find(x => x.where === 'US' && x.region === 'MA');
      must(!walk(ids.routeStates).find(n => n.attrs['data-place'] === 'US-MA').classList.contains('on'), 'routeStates chip is not .on while price amount is empty');
      maRow.box.value = '3.89'; maRow.box.oninput();
      must(walk(ids.routeStates).find(n => n.attrs['data-place'] === 'US-MA').classList.contains('on'), 'typing price in amount.oninput activates routeStates .on chip immediately');
      maRow.regionSelect.value = 'CO'; maRow.regionSelect.onchange();
      must(!walk(ids.routeStates).find(n => n.attrs['data-place'] === 'US-MA').classList.contains('on'), 'changing region dropdown updates routeStates .on chip immediately');
      maRow.regionSelect.value = 'MA'; maRow.regionSelect.onchange();
      must(walk(ids.routeStates).find(n => n.attrs['data-place'] === 'US-MA').classList.contains('on'), 'switching region back to MA restores .on chip');
      maRow.box.value = ''; maRow.box.oninput();
      must(!walk(ids.routeStates).find(n => n.attrs['data-place'] === 'US-MA').classList.contains('on'), 'clearing price in amount.oninput clears routeStates .on chip');
      p.ownPrices.splice(0, p.ownPrices.length);
    }
    const gLink = walk(ids.result).find(n => n.id === 'link-google'), aLink = walk(ids.result).find(n => n.id === 'link-apple'), abrpLink = walk(ids.result).find(n => n.id === 'link-abrp'), wazeLink = walk(ids.result).find(n => n.id === 'link-waze'), withStopsCb = walk(ids.result).find(n => n.id === 'share-with-stops');
    must(gLink && aLink && abrpLink && wazeLink && withStopsCb, 'share bar renders Google, Apple, ABRP, Waze and + planned stops toggle');
    const psLink = walk(ids.result).find(n => n.tag === 'a' && n.textContent === 'PlugShare');
    const stopWaze = walk(ids.result).find(n => n.tag === 'a' && n.className === 'inline-nav' && n.textContent === 'Waze');
    must(psLink && psLink.attrs['aria-label'] === 'View Supercharger on PlugShare' && stopWaze && stopWaze.attrs['aria-label'] === 'Open Supercharger in Waze', 'EV charging stop includes contextual Waze and PlugShare aria-labels');
    withStopsCb.checked = true; withStopsCb.onchange();
    must(gLink.href.includes('waypoints=3,3') && walk(ids.result).find(n => n.id === 'share-note').textContent.includes('up to 9'), '+ planned stops updates href and displays truncation note');
    copiedText = null;
    const copyBtn = walk(ids.result).find(n => n.id === 'copy-summary');
    copyBtn.onclick(); await settle();
    must(exportedResult && exportedResult.format === 'summary' && copiedText && copiedText.includes('# Trip summary') && ids.status.textContent === 'Copied trip summary.' && copyBtn.textContent === 'Copied', 'Copy summary posts format: summary and confirms copy when clipboard succeeds');
    // copyTripSummary reports failure instead of false Copied when clipboard rejects or is unavailable
    copyBtn.textContent = 'Copy summary';
    nav.clipboard = { writeText: async () => { throw new Error('denied'); } };
    copyBtn.onclick(); await settle();
    must(ids.status.textContent === 'Could not copy to clipboard.' && ids.status.className === 'error' && copyBtn.textContent === 'Copy summary', 'Copy summary shows error feedback when clipboard write rejects');
    nav.clipboard = null;
    copyBtn.onclick(); await settle();
    must(ids.status.textContent === 'Could not copy to clipboard.' && ids.status.className === 'error' && copyBtn.textContent === 'Copy summary', 'Copy summary shows error feedback when clipboard API is unavailable');
    nav.clipboard = { writeText: async t => { copiedText = t; } };
    await p.saveResult('gpx');
    must(exportedResult && exportedResult.format === 'gpx' && exportedResult.result && exportedResult.result.trip_id === 'tok-123', 'GPX export sends {result, format: "gpx"}');
    // 2b. XSS regression checks across sourcesSection, shareBar, openInfo, renderLabOutput, and renderRoadTripDetail
    const xssRes = JSON.parse(fs.readFileSync(answers[0]));
    xssRes.references = [
      { title: 'Safe EPA', url: 'https://www.fueleconomy.gov/', verified: true },
      { title: 'Bad JS Ref', url: 'javascript:alert(1)', verified: true },
      { title: 'Bad Data Ref', url: 'data:text/html,<svg onload=alert(1)>', verified: true },
    ];
    xssRes.links = {
      google_maps: { url: 'javascript:alert(1)', waypoints: 0, truncated: false, note: null },
      google_maps_with_stops: { url: 'javascript:alert(2)', waypoints: 1, truncated: false, note: null },
      apple_maps: { url: 'https://maps.apple.com/directions?source=1,1&destination=2,2', waypoints: 0, truncated: false, note: null },
      apple_maps_with_stops: { url: 'data:text/html,evil', waypoints: 1, truncated: false, note: null },
      waze: { url: 'javascript:alert(3)', stops: [] },
      abrp: 'data:text/html,evil',
      osm: 'https://www.openstreetmap.org/directions?from=1,1&to=2,2',
    };
    p.render(xssRes);
    const xssLinks = walk(ids.result).filter(n => n.tag === 'a');
    must(xssLinks.every(a => /^https?:\/\//i.test(a.href || '')), 'result DOM never renders non-http(s) hrefs: ' + xssLinks.map(a => a.href).join(','));
    must(!walk(ids.result).some(n => n.id === 'link-google' || n.id === 'link-abrp' || n.id === 'link-waze' || n.id === 'share-with-stops'), 'shareBar drops unsafe nav links and unsafe stops toggle');
    must(walk(ids.result).some(n => n.id === 'link-apple') && walk(ids.result).some(n => n.id === 'link-osm'), 'shareBar preserves safe https nav links');
    must(ids.result.text().includes('Bad JS Ref') && ids.result.text().includes('Bad Data Ref'), 'sourcesSection renders unsafe ref titles as plain text');
    p.render(rich);
    // 2c. pricePower refreshes existing #ownPrices rows with/without fuel selector when adding/removing 2nd car
    carMode = 'manual'; ids.cons.value = '30'; ids.consUnit.value = 'mpg';
    p.ownPrices.splice(0, p.ownPrices.length);
    ids.addPrice.onclick();
    const fuelLabels = () => walk(ids.ownPrices).filter(n => n.tag === 'select' && n.attrs['aria-label'] === 'Fuel');
    must(fuelLabels().length === 0, 'single-car #ownPrices row omits Fuel selector');
    ids.addCar.onclick(); await settle();
    must(p.cars.length === 2 && fuelLabels().length === 1, 'adding 2nd car refreshes existing #ownPrices row to show Fuel selector');
    walk(ids.cars).find(n => n.textContent === '×').onclick(); await settle();
    must(p.cars.length === 1 && fuelLabels().length === 0, 'removing 2nd car refreshes existing #ownPrices row to hide Fuel selector');
    p.ownPrices.splice(0, p.ownPrices.length);
    // 3. (?) Educational Info Popover: popover="manual", aria-modal, aria-expanded, same-trigger toggle, infoAsk race, HTML nesting check
    must(html.includes('<div id="infoPop" popover="manual" role="dialog" aria-modal="true"'), '#infoPop uses popover=manual and aria-modal=true');
    const bodyHtml = html.split('<body>')[1].split('<script>')[0];
    must([...bodyHtml.matchAll(/<(label|summary)\b[^>]*>[\s\S]*?<\/\1>/g)].every(m => !m[0].includes('info-btn')), 'no .info-btn nested inside <label> or <summary>');
    const infoTrigger = walk(ids.result).find(n => n.className === 'info-btn' && n.attrs['data-info'] === 'factors');
    const infoTrigger2 = walk(ids.result).find(n => n.className === 'info-btn' && n.attrs['data-info'] === 'cost-range');
    must(infoTrigger && infoTrigger.attrs['aria-haspopup'] === 'dialog' && infoTrigger.attrs['aria-expanded'] === 'false', 'factors heading has (?) info button with dialog ARIA');
    infoTrigger.onclick(); await settle();
    must(p.infoOpen && !ids.infoPop.hidden && infoTrigger.attrs['aria-expanded'] === 'true' && ids.infoTitle.textContent === 'What drives the cost and CO₂' && ids.infoBody.text().includes('Drive well:'), '(?) popover opens with title, explanation, tip, refs, and aria-expanded=true');
    // clicking same trigger toggles closed cleanly and restores focus
    infoTrigger.onclick();
    must(!p.infoOpen && ids.infoPop.hidden && infoTrigger.attrs['aria-expanded'] === 'false' && document.focused === infoTrigger, 'clicking same (?) trigger toggles closed cleanly');
    // capture-phase scrim guard: outside click over another button (#open) closes #infoPop without triggering #open
    infoTrigger.fire('click'); await settle();
    must(p.infoOpen && !ids.infoPop.hidden && infoTrigger.attrs['aria-expanded'] === 'true', 'capture-phase click on (?) trigger opens #infoPop');
    let openClicks = 0;
    const prevFileClick = ids.file.click;
    ids.file.click = () => { openClicks++; };
    const outsideEv = ids.open.fire('click');
    ids.file.click = prevFileClick;
    must(!p.infoOpen && ids.infoPop.hidden && outsideEv.defaultPrevented && outsideEv.propagationStopped && openClicks === 0, 'clicking outside button (#open) while #infoPop is open closes #infoPop without triggering #open');
    ids.file.click = () => { openClicks++; };
    ids.open.fire('click');
    ids.file.click = prevFileClick;
    must(openClicks === 1, 'clicking #open after #infoPop closes triggers #open normally');
    // capture-phase click switching to a different (?) trigger and toggling same (?) trigger closed
    infoTrigger.fire('click'); await settle();
    infoTrigger2.fire('click'); await settle();
    must(p.infoOpen && !ids.infoPop.hidden && ids.infoTitle.textContent === 'Cost estimate & range' && infoTrigger.attrs['aria-expanded'] === 'false' && infoTrigger2.attrs['aria-expanded'] === 'true', 'capture-phase click on a different (?) trigger switches #infoPop directly');
    const insideEv = ids.infoBody.children[0].fire('click');
    must(p.infoOpen && !ids.infoPop.hidden && !insideEv.propagationStopped, 'clicking inside #infoPop does not close it');
    infoTrigger2.fire('click');
    must(!p.infoOpen && ids.infoPop.hidden && infoTrigger2.attrs['aria-expanded'] === 'false' && document.focused === infoTrigger2, 'capture-phase click on same (?) trigger closes #infoPop and restores focus');
    // reopen and close with Escape
    infoTrigger.onclick(); await settle();
    document.on.keydown({ key: 'Escape' });
    must(!p.infoOpen && ids.infoPop.hidden && infoTrigger.attrs['aria-expanded'] === 'false' && document.focused === infoTrigger, 'Escape closes (?) popover and restores focus to trigger');
    // infoAsk race: earlier slow /api/explain resolution must not overwrite a newer trigger or reopen after close
    p.resetExplain();
    let releaseSlowExplain = null;
    explainHold = new Promise(ok => { releaseSlowExplain = ok; });
    const firstAsk = p.openInfo('cruising-speed', infoTrigger2);
    const secondAsk = p.openInfo('factors', infoTrigger);
    await secondAsk;
    must(p.infoOpen && ids.infoTitle.textContent === 'What drives the cost and CO₂' && infoTrigger.attrs['aria-expanded'] === 'true', 'newer trigger resolves first cleanly');
    releaseSlowExplain(); await firstAsk;
    must(p.infoOpen && ids.infoTitle.textContent === 'What drives the cost and CO₂' && infoTrigger2.attrs['aria-expanded'] === 'false', 'stale slow openInfo does not overwrite newer trigger');
    p.closeInfo(true);
    p.resetExplain();
    explainHold = new Promise(ok => { releaseSlowExplain = ok; });
    const cancelledAsk = p.openInfo('cruising-speed', infoTrigger2);
    p.closeInfo(false);
    releaseSlowExplain(); await cancelledAsk;
    must(!p.infoOpen && ids.infoPop.hidden, 'closing while openInfo is in flight prevents stale reopen');
    // openInfo sanitizes javascript:/data: refs and positionInfoPop closes when trigger is detached
    p.setExplain({ xss: { title: 'XSS Check', what: 'Safe text', refs: [{ title: 'Good Ref', url: 'https://example.org/doc' }, { title: 'Evil JS', url: 'javascript:alert(1)' }, { title: 'Evil Data', url: 'data:text/html,hi' }] } });
    const detTrigger = new Node('button');
    ids.result.append(detTrigger);
    await p.openInfo('xss', detTrigger);
    const infoLinks = walk(ids.infoBody).filter(n => n.tag === 'a');
    must(p.infoOpen && infoLinks.length === 1 && infoLinks[0].href === 'https://example.org/doc' && ids.infoBody.text().includes('Evil JS') && ids.infoBody.text().includes('Evil Data'), 'openInfo sanitizes unsafe ref URLs to plain text');
    detTrigger.remove();
    p.positionInfoPop();
    must(!p.infoOpen && ids.infoPop.hidden, 'positionInfoPop closes #infoPop when its trigger is detached');
    p.resetExplain();
    // 4. .kmz bytes_b64 upload (with 256 KB cap) & Paste map link (with inline ShortLinkError)
    opened = { kind: 'stops', notes: [], trip: { stops: [{ place: 'Stop X', at: '10.0,20.0' }, { place: 'Stop Y', at: '11.0,21.0' }] } };
    let bigKmzErr = '';
    try { await p.readFile('huge.kmz', new Uint8Array(256 * 1024 + 1)); } catch (e) { bigKmzErr = e.message; }
    must(bigKmzErr.includes('too large'), '.kmz above 256 KB is rejected client-side');
    await p.readFile('route.kmz', new Uint8Array([0x50, 0x4b, 0x03, 0x04])); await settle();
    must(sentFile && sentFile.name === 'route.kmz' && sentFile.bytes_b64 === 'UEsDBA==', '.kmz sends bytes_b64 to /api/import');
    ids.pasteLinkBtn.onclick();
    must(!ids.pasteLinkBox.hidden && document.focused === ids.pasteLinkInput, 'Paste map link opens inline URL box');
    importError = "Couldn't expand that short map link.";
    ids.pasteLinkInput.value = 'https://maps.app.goo.gl/abc';
    await p.importMapUrl();
    must(ids.pasteLinkInput.attrs['aria-invalid'] === 'true' && !ids.pasteLinkBox.hidden, 'ShortLinkError marks pasteLinkInput inline');
    ids.pasteLinkInput.value = 'https://www.google.com/maps/dir/A/B';
    await p.importMapUrl(); await settle();
    must(sentFile && sentFile.text === 'https://www.google.com/maps/dir/A/B' && sentFile.name === '' && ids.pasteLinkBox.hidden, 'valid map URL imports cleanly and closes paste box');
    // 5. Top-level nav (navPlanner / navRoadtrips / navExplore / navHome), Explore 6 physics labs + Your Trip expired trip_id handling
    must(!ids.labOutput.attrs['aria-live'], '#labOutput omits aria-live to avoid slider screen-reader flood');
    must(p.activeView === 'planner' && !ids.page.hidden && ids.roadtrips.hidden && ids.explore.hidden && ids.navPlanner.classList.contains('on'), 'initial view is planner');
    must(ids.headStatus.hidden, '#headStatus is hidden when status and clock are empty');
    // 4b. Live route conditions pills (#pillWeather, #pillHills) surface weather & hills even when collapsed
    ids.drivingBox.open = false;
    ids.temp_on.checked = true; ids.temp_mode.value = 'weather'; ids.hills.checked = true;
    ids.temp_mode.fire('change');
    must(ids.pillWeatherText.textContent === 'Live weather: On' && ids.pillWeather.classList.contains('on'), 'pillWeather shows Live weather: On by default');
    must(ids.pillHillsText.textContent === 'Hills & grade: On' && ids.pillHills.classList.contains('on'), 'pillHills shows Hills & grade: On by default');
    ids.pillWeather.onclick();
    must(ids.drivingBox.open && document.focused === ids.temp_mode && ids.pillWeather.attrs['aria-expanded'] === 'true', 'clicking pillWeather opens drivingBox and focuses #temp_mode');
    ids.temp_mode.value = 'mild'; ids.temp_mode.fire('input');
    must(ids.pillWeatherText.textContent === 'Weather: Mild' && !ids.pillWeather.classList.contains('on'), 'pillWeather updates to Weather: Mild');
    ids.temp_mode.value = 'enter'; ids.temp.value = '20F'; ids.temp.fire('input');
    must(ids.pillWeatherText.textContent === 'Temp: 20F' && ids.pillWeather.classList.contains('on'), 'pillWeather updates to entered temperature');
    ids.temp_on.checked = false; ids.temp_on.fire('input');
    must(ids.pillWeatherText.textContent === 'Temp adj: Off' && !ids.pillWeather.classList.contains('on'), 'pillWeather shows Temp adj: Off when unchecked');
    ids.drivingBox.open = false;
    ids.pillWeather.onclick();
    must(ids.drivingBox.open && document.focused === ids.temp_on, 'clicking pillWeather when off focuses #temp_on');
    ids.drivingBox.open = false;
    ids.pillHills.onclick();
    must(ids.drivingBox.open && document.focused === ids.hills, 'clicking pillHills opens drivingBox and focuses #hills');
    ids.hills.checked = false; ids.hills.fire('change');
    must(ids.pillHillsText.textContent === 'Hills: Off' && !ids.pillHills.classList.contains('on'), 'pillHills updates to Hills: Off when unchecked');
    ids.temp_on.checked = true; ids.temp_mode.value = 'weather'; ids.temp.value = ''; ids.hills.checked = true; ids.drivingBox.open = false;
    ids.temp_mode.fire('change');
    must(ids.pillWeatherText.textContent === 'Live weather: On' && ids.pillHillsText.textContent === 'Hills & grade: On', 'condition pills reset cleanly');
    // Reset #units back to default metric after the US-unit bike-marin-climb demo fixture
    ids.units.value = 'metric'; ids.units.fire('change');
    ids.navExplore.onclick(); await settle();
    must(p.activeView === 'explore' && ids.navExplore.attrs['aria-current'] === 'page' && !ids.navPlanner.attrs['aria-current'] && ids.page.hidden && ids.roadtrips.hidden && !ids.explore.hidden && exploredBody && exploredBody.lab === 'speed' && exploredBody.params.units === 'metric', 'navExplore opens Explore lab in metric by default and runs speed experiment');
    must(ids.labUnitMetric.attrs['aria-pressed'] === 'true' && ids.rtUnitMetric.attrs['aria-pressed'] === 'true', 'Explore and Road Trips default to metric units');
    must(walk(ids.labTabs).filter(n => n.tag === 'button').length === 7 && walk(ids.labTabs).some(n => n.id === 'labTab-cycling') && !walk(ids.labTabs).some(n => n.id === 'labTab-roadtrips'), 'Explore has exactly 7 physics labs including Cycling');
    must(walk(ids.labTabs).every(n => n.tag !== 'button' || n.attrs['aria-controls'] === 'labPanel') && ids.labPanel.attrs['aria-labelledby'] === 'labTab-speed', 'Lab tabs wire aria-controls and panel aria-labelledby');
    const vehSel = walk(ids.labControls).find(n => n.id === 'lab-vehicle-type');
    must(vehSel && vehSel.children.every(o => (o.textContent.includes('L/100 km') || o.textContent.includes('kWh/100 km')) && (o.textContent.includes('MPG') || o.textContent.includes('kWh/100 mi'))), 'Explore Vehicle type options display both metric and US units');
    const speedSvg = walk(ids.labOutput).find(n => n.tag === 'svg');
    must(speedSvg && walk(speedSvg).filter(n => n.tag === 'polyline').length === 1 && walk(speedSvg).some(n => n.tag === 'desc') && speedSvg.text().includes('Cruising speed') && speedSvg.text().includes('Trip cost') && !speedSvg.text().includes('240m'), 'Speed SVG is single-axis with X/Y axis titles, desc, and no right-axis driving-time curve');
    must(walk(ids.labOutput).some(n => n.className === 'lab-takeaway' && n.attrs['aria-live'] === 'polite') && ids.labOutput.text().includes('$22.50'), 'Explore renders inline SVG chart, aria-live takeaway, and KPIs');
    const speedInfoBtn = walk(ids.labOutput).find(n => n.className === 'info-btn' && n.attrs['data-info'] === 'cruising-speed');
    must(speedInfoBtn && speedInfoBtn.attrs['aria-haspopup'] === 'dialog' && speedInfoBtn.attrs['aria-expanded'] === 'false', 'Speed lab output heading has (?) info button');
    for (const lab of ['temp', 'charging', 'towing', 'grid', 'cycling', 'trip']) {
      walk(ids.labTabs).find(n => n.id === 'labTab-' + lab).onclick(); await settle();
      const chartSvg = walk(ids.labOutput).find(n => n.tag === 'svg');
      must(exploredBody && exploredBody.lab === lab && chartSvg && walk(chartSvg).some(n => n.tag === 'desc') && !/\[object|undefined|NaN/.test(ids.labOutput.text()), 'Explore tab renders cleanly with SVG desc: ' + lab);
      const labInfos = [...walk(ids.labControls), ...walk(ids.labOutput)].filter(n => n.className === 'info-btn');
      must(labInfos.length >= 2 && labInfos.every(b => b.attrs['aria-haspopup'] === 'dialog' && b.closest('label') === null && b.closest('summary') === null), 'Explore tab exposes accessible (?) info buttons never nested in label/summary: ' + lab);
      if (lab === 'charging') {
        must(ids.labOutput.text().includes("Car's max power") && ids.labOutput.text().includes('80% slowdown') && chartSvg.text().includes('Battery charge (%)') && chartSvg.text().includes('Charging power (kW)'), 'Charging chart uses plain copy and explicit axis titles');
      }
      if (lab === 'towing') {
        must(chartSvg.text().includes('Extra energy use (%)') && walk(chartSvg).some(n => n.tag === 'rect' && n.attrs.fill === 'var(--wind)'), 'Towing chart renders X-axis title and distinct teal wind bar');
        must(labInfos.some(b => b.attrs['data-info'] === 'hills') && labInfos.some(b => b.attrs['data-info'] === 'towing'), 'Towing tab includes both hills and towing (?) buttons');
      }
      if (lab === 'grid') {
        const caBtn = walk(ids.labControls).find(n => n.id === 'lab-preset-CA');
        const frBtn = walk(ids.labControls).find(n => n.id === 'lab-preset-FR');
        const usBtn = walk(ids.labControls).find(n => n.id === 'lab-preset-US');
        must(walk(ids.labControls).filter(n => n.tag === 'button' && n.classList.contains('lab-preset')).length === 8 && caBtn && caBtn.textContent === 'Canada' && caBtn.attrs['aria-pressed'] === 'false', 'grid presets include all 8 countries including Canada (CA)');
        must(usBtn && usBtn.attrs['aria-pressed'] === 'true' && frBtn && frBtn.attrs['aria-pressed'] === 'false', 'grid presets expose aria-pressed');
        document.activeElement = caBtn;
        caBtn.onclick(); await settle();
        must(exploredBody.params.country === 'CA' && document.focused && document.focused.id === 'lab-preset-CA' && walk(ids.labControls).find(n => n.id === 'lab-preset-CA').attrs['aria-pressed'] === 'true', 'Canada grid preset sends country=CA, preserves focus, and updates aria-pressed');
        document.activeElement = walk(ids.labControls).find(n => n.id === 'lab-preset-FR');
        document.activeElement.onclick(); await settle();
        must(document.focused && document.focused.id === 'lab-preset-FR' && walk(ids.labControls).find(n => n.id === 'lab-preset-FR').attrs['aria-pressed'] === 'true', 'grid preset preserves focus across rebuild and updates aria-pressed');
        delete document.activeElement;
        const gridSlider = walk(ids.labControls).find(n => n.id === 'lab-electricity-grid-co-e');
        gridSlider.value = '250'; gridSlider.oninput();
        must(walk(ids.labControls).filter(n => n.className === 'lab-preset').every(b => b.attrs['aria-pressed'] === 'false'), 'manual grid slider resets preset aria-pressed to false');
      }
      if (lab === 'cycling') {
        must(walk(ids.labControls).filter(n => n.tag === 'input' && n.type === 'range').length === 14, 'Cycling lab renders all 14 range controls (route/environment, fueling, weights, physiology)');
        for (const sid of ['lab-altitude', 'lab-temperature', 'lab-humidity', 'lab-steepest-climb-grade', 'lab-on-bike-carb-intake', 'lab-carb-snack-price', 'lab-rider-weight', 'lab-bicycle-weight', 'lab-bike-type', 'lab-riding-position', 'lab-clothing', 'lab-helmet', 'lab-vo-max', 'lab-resting-hr', 'lab-max-hr']) {
          must(Boolean(document.getElementById(sid)), 'Cycling lab renders control #' + sid);
        }
        const zBtns = [1, 2, 3, 4, 5].map(z => document.getElementById('lab-zone-' + z));
        must(zBtns.every(Boolean) && zBtns[1].attrs['aria-pressed'] === 'true' && zBtns[3].attrs['aria-pressed'] === 'false', 'Cycling lab renders Z1-Z5 effort zone buttons with Z2 active by default');
        // 4-way instant single-axis chart switcher: zero extra network requests, explicit X/Y axis titles, focus preserved
        const chartBar = document.getElementById('labCyclingCharts');
        must(chartBar && chartBar.attrs.role === 'group' && chartBar.attrs['aria-label'] === 'Cycling chart view' && chartBar.children.length === 4, 'Cycling lab renders 4-way chart switcher group');
        const exploreCallsBefore = asked.filter(u => u === '/api/explore').length;
        const chartChecks = [
          ['elevation', 'Energy burned (kcal)', 'Elevation climbed (m)', '1,392 kcal'],
          ['power_speed', 'Power required (W)', 'Speed (km/h)', 'Aero > roll: 17.1 km/h'],
          ['glycogen', 'Remaining glycogen (g)', 'Distance (km)', '0 g (Bonk)'],
          ['altitude', 'Sustainable FTP (W)', 'Altitude (m)', '218 W (100%)'],
        ];
        for (const [cid, yTitle, xTitle, ann] of chartChecks) {
          const btn = document.getElementById('lab-chart-' + cid);
          must(Boolean(btn), 'Cycling chart switcher includes #lab-chart-' + cid);
          btn.focus();
          btn.onclick();
          const curSvg = walk(ids.labOutput).find(n => n.tag === 'svg');
          must(btn.attrs['aria-pressed'] === 'true' && document.focused === btn, 'Clicking chart pill updates aria-pressed and preserves focus: ' + cid);
          must(curSvg && walk(curSvg).some(n => n.tag === 'desc') && curSvg.text().includes(yTitle) && curSvg.text().includes(xTitle) && curSvg.text().includes(ann), 'Cycling chart renders single-axis SVG with X/Y titles and annotation for ' + cid + ': ' + (curSvg && curSvg.text()));
        }
        must(asked.filter(u => u === '/api/explore').length === exploreCallsBefore, 'Switching all 4 Cycling charts makes zero extra /api/explore requests');
        document.getElementById('lab-chart-elevation').onclick();
        const bd = document.getElementById('lab-cycling-breakdown');
        must(bd && bd.text().includes('Flat: 1,100 kcal') && bd.text().includes('Hills: +292 kcal') && bd.text().includes('Wind:'), 'Cycling lab shows Flat / Hills / Wind breakdown caption');
        const aeroCard = document.getElementById('lab-cycling-aero'), physCard = document.getElementById('lab-cycling-phys'), perfCard = document.getElementById('lab-cycling-perf'), fuelCard = document.getElementById('lab-cycling-fuel'), cmpCard = document.getElementById('lab-cycling-compare'), zonesWrap = document.getElementById('lab-cycling-zones');
        must(aeroCard && aeroCard.text().includes('0.388 m²') && aeroCard.text().includes('0.0045') && aeroCard.text().includes('17.1 km/h') && aeroCard.text().includes('+26 W'), 'Cycling lab renders Aerodynamics & Power card with aero crossover speed');
        must(physCard && physCard.text().includes('48 · Good') && physCard.text().includes('218 W · 2.91 W/kg') && physCard.text().includes('Z2 Endurance') && physCard.text().includes('TSS 118') && physCard.text().includes('3.6 / 5.0 · Improving') && physCard.text().includes('+6 bpm drift'), 'Cycling lab renders Physiology & Training Load card');
        must(perfCard && perfCard.text().includes('640 m/h · Recreational') && perfCard.text().includes('Rec. 34x32 · 34x28 at 69 rpm') && perfCard.text().includes('Drop 1 kg bike weight') && perfCard.text().includes('Ride in drops (vs. hoods)'), 'Cycling lab renders Performance, VAM & Gearing card with marginal gains');
        must(fuelCard && fuelCard.text().includes('50% carbs / 50% fat · 68 g carbs/h') && fuelCard.text().includes('48% left at 30 g/h · unfueled bonk ~44 km') && fuelCard.text().includes('60 g/h · Single-source carbs') && fuelCard.text().includes('2.2 L · 2.9 × 750 mL bottles') && fuelCard.text().includes('656 mg/h · 1,793 mg total'), 'Cycling lab renders Fueling, Glycogen & Hydration card');
        must(cmpCard && cmpCard.text().includes('Cycling vs. Driving & Annual Impact (1 ride/week)') && cmpCard.text().includes('$0.33') && cmpCard.text().includes('8.1 kg') && cmpCard.text().includes('2,600 km') && cmpCard.text().includes('WHO HEAT'), 'Cycling lab renders Cycling vs. Driving & Annual Impact card');
        const zRows = walk(zonesWrap).filter(n => n.tag === 'tr' && n.parent && n.parent.tag === 'tbody');
        must(zRows.length === 5 && zRows[1].classList.contains('chosen') && !zRows[3].classList.contains('chosen'), 'Cycling 5-zone table highlights active Z2 row with tr.chosen');
        const zHeads = walk(zonesWrap).filter(n => n.tag === 'th');
        must(zHeads.length === 4 && zHeads.every(th => th.attrs.scope === 'col'), '#lab-cycling-zones <th> headers all set scope="col"');
        // renderLabOutput sanitizes unsafe reference URLs and syncs cycling chart pills on empty-chart fallback
        p.renderLabOutput({
          lab: 'cycling', title: 'Cycling XSS & Fallback', units: 'metric',
          kpis: [{ label: 'Energy', value: '500 kcal' }],
          charts: { elevation: { points: [{ climb: 0, kcal: 300 }, { climb: 500, kcal: 600 }] }, power_speed: { points: [] } },
          references: [{ title: 'Good Lab Ref', url: 'https://example.org/lab' }, { title: 'Bad Lab JS', url: 'javascript:alert(1)' }],
        });
        const labRefLinks = walk(ids.labOutput).filter(n => n.tag === 'a');
        must(labRefLinks.length === 1 && labRefLinks[0].href === 'https://example.org/lab' && ids.labOutput.text().includes('Bad Lab JS'), 'renderLabOutput renders unsafe reference URLs as plain text');
        document.getElementById('lab-chart-power_speed').onclick();
        must(document.getElementById('lab-chart-elevation').attrs['aria-pressed'] === 'true' && document.getElementById('lab-chart-power_speed').attrs['aria-pressed'] === 'false', 'cycling chart pill syncs aria-pressed back to elevation on empty-chart fallback');
        await new Promise(r => setTimeout(r, 10));
        walk(ids.labTabs).find(n => n.id === 'labTab-cycling').onclick(); await settle();
        // Changing zone, clothing, bike weight, plus new sliders (altitude, temp, humidity, intake, max_grade) updates params and rerenders cards
        zBtns[3].onclick(); await settle();
        const clothSel = document.getElementById('lab-clothing');
        clothSel.value = 'jacket'; clothSel.onchange(); await settle();
        const bikeWtSlider = document.getElementById('lab-bicycle-weight');
        bikeWtSlider.value = '14'; bikeWtSlider.oninput();
        const altSlider = document.getElementById('lab-altitude');
        altSlider.value = '2000'; altSlider.oninput();
        const tempSlider = document.getElementById('lab-temperature');
        tempSlider.value = '30'; tempSlider.oninput();
        const humSlider = document.getElementById('lab-humidity');
        humSlider.value = '75'; humSlider.oninput();
        const intakeSlider = document.getElementById('lab-on-bike-carb-intake');
        intakeSlider.value = '75'; intakeSlider.oninput();
        const gradeSlider = document.getElementById('lab-steepest-climb-grade');
        gradeSlider.value = '14'; gradeSlider.oninput();
        await new Promise(r => setTimeout(r, 60)); await settle();
        must(exploredBody.params.zone === 4 && exploredBody.params.clothing === 'jacket' && exploredBody.params.bike_weight === 14 && exploredBody.params.altitude === 2000 && exploredBody.params.temp === 30 && exploredBody.params.humidity === 75 && exploredBody.params.intake === 75 && exploredBody.params.max_grade === 14, 'Cycling controls send updated zone, clothing, bike_weight, altitude, temp, humidity, intake, and max_grade params');
        must(zBtns[3].attrs['aria-pressed'] === 'true' && zBtns[1].attrs['aria-pressed'] === 'false', 'Clicking Z4 updates aria-pressed on zone buttons');
        const aeroCard2 = document.getElementById('lab-cycling-aero'), physCard2 = document.getElementById('lab-cycling-phys'), perfCard2 = document.getElementById('lab-cycling-perf'), fuelCard2 = document.getElementById('lab-cycling-fuel'), zonesWrap2 = document.getElementById('lab-cycling-zones');
        must(aeroCard2.text().includes('0.465 m²') && aeroCard2.text().includes('+48 W') && physCard2.text().includes('Z4 Threshold · 209 W') && physCard2.text().includes('218 W sea level') && physCard2.text().includes('High'), 'Cycling output cards update for Z4 + jacket + altitude + heat');
        must(perfCard2.text().includes('Rec. 30x34 · 34x28 at 52 rpm') && perfCard2.text().includes('Below 65 rpm'), 'Cycling performance card shows low-cadence warning on steep 14% ramp');
        must(fuelCard2.text().includes('Dual-source glucose:fructose'), 'Cycling fueling card switches to dual-source gut mix above 60 g/h');
        const zRows2 = walk(zonesWrap2).filter(n => n.tag === 'tr' && n.parent && n.parent.tag === 'tbody');
        must(zRows2.length === 5 && zRows2[3].classList.contains('chosen') && !zRows2[1].classList.contains('chosen'), 'Cycling 5-zone table moves tr.chosen highlight to Z4');
        // Cycling (?) buttons open #infoPop with verified sources
        const aeroInfo = walk(ids.labOutput).find(n => n.className === 'info-btn' && n.attrs['data-info'] === 'cycling-aero');
        const physInfo = walk(ids.labOutput).find(n => n.className === 'info-btn' && n.attrs['data-info'] === 'cycling-physiology');
        must(Boolean(aeroInfo && physInfo), 'Cycling output renders cycling-aero and cycling-physiology (?) buttons');
        aeroInfo.onclick(); await settle();
        must(p.infoOpen && !ids.infoPop.hidden && ids.infoTitle.textContent.includes('Cycling aerodynamics') && ids.infoBody.text().includes('Martin et al.'), 'Cycling aero (?) opens #infoPop with Martin et al. source');
        p.closeInfo(false);
        physInfo.onclick(); await settle();
        must(p.infoOpen && !ids.infoPop.hidden && ids.infoTitle.textContent.includes('Cyclist physiology') && ids.infoBody.text().includes('Swain & Leutholtz'), 'Cycling physiology (?) opens #infoPop with Swain & Leutholtz source');
        p.closeInfo(false);
      }
      if (lab === 'trip') {
        must(chartSvg.text().includes('0%') && chartSvg.text().includes('Change vs. baseline (%)'), 'Trip chart shows 0% label and X-axis title');
      }
    }
    // expired trip_id clears badge and swaps controls to Go to Planner + shows expiry warning
    const tripTabBtn = walk(ids.labTabs).find(n => n.id === 'labTab-trip');
    must(tripTabBtn.text().includes('●') && walk(tripTabBtn).some(n => n.attrs['aria-hidden'] === 'true' && n.textContent.includes('●')) && walk(tripTabBtn).some(n => n.className === 'sr-only') && walk(ids.labControls).some(n => n.id === 'lab-trip-reset'), 'live trip_id shows accessible ● badge and trip controls');
    exploreError = { status: 400, error: 'This trip is no longer in memory. Run Estimate again.' };
    walk(ids.labTabs).find(n => n.id === 'labTab-trip').onclick(); await settle();
    must(p.last.trip_id === null && !walk(ids.labTabs).find(n => n.id === 'labTab-trip').text().includes('●') && ids.labControls.text().includes('No trip planned yet') && walk(ids.labControls).some(n => n.id === 'lab-trip-goto' && n.textContent === 'Go to Planner') && ids.labOutput.text().includes('no longer in memory'), 'expired trip_id clears ● badge, swaps controls to plain-copy Go to Planner, and shows expiry message');
    // Home/End key support on the 7 lab tabs
    walk(ids.labTabs).find(n => n.id === 'labTab-trip').fire('keydown', { key: 'Home' }); await settle();
    must(ids.labPanel.attrs['aria-labelledby'] === 'labTab-speed', 'Home key jumps to first lab tab');
    walk(ids.labTabs).find(n => n.id === 'labTab-speed').fire('keydown', { key: 'End' }); await settle();
    must(ids.labPanel.attrs['aria-labelledby'] === 'labTab-trip', 'End key jumps to last lab tab (Your Trip)');
    // Returning to Planner via Planner nav button or Drive Well brand wordmark does NOT trigger an estimate
    const estimatesBeforeNavBack = bodies.length;
    ids.navPlanner.onclick(); await settle();
    must(p.activeView === 'planner' && !ids.page.hidden && ids.explore.hidden && ids.roadtrips.hidden && ids.navPlanner.attrs['aria-current'] === 'page' && bodies.length === estimatesBeforeNavBack, 'navPlanner returns to Planner without triggering an estimate');
    // 6. Two-Panel Master-Detail Road Trips section: 6 themes, Driving/Cycling mode filter, region pills, search, filters, auto-select, #rtDetail map/sources/links/special_links, stale-race guard, synced units, Load into Planner (incl. cycling -> bicycle preset)
    must(/\.rt-item\s*\{[^}]*grid-template-columns:\s*minmax\(0,\s*1fr\)[^}]*justify-content:\s*stretch[^}]*text-align:\s*left/.test(html) && /\.rt-item-top\s*\{[^}]*width:\s*100%[^}]*display:\s*flex[^}]*justify-content:\s*space-between/.test(html) && /\.rt-item-title\s*\{[^}]*flex:\s*1[^}]*min-width:\s*0[^}]*text-align:\s*left/.test(html), '.rt-item, .rt-item-top, and .rt-item-title enforce flush-left alignment CSS');
    ids.navRoadtrips.onclick(); await settle();
    must(p.activeView === 'roadtrips' && ids.page.hidden && ids.explore.hidden && !ids.roadtrips.hidden && ids.navRoadtrips.attrs['aria-current'] === 'page', 'navRoadtrips opens dedicated Road Trips section');
    must(ids.rtTheme.children.map(o => o.value).join(',') === ',coastal,mountain,desert,forest,historic,urban', 'Road Trips narrows #rtTheme to 6 non-overlapping themes');
    must(ids.rtMeta.textContent === '4 routes' && ids.rtList.children.length === 4, 'Road Trips loads catalog and renders 4 rows: ' + ids.rtMeta.textContent);
    // Semantic phrasing check: <button class="rt-item"> contains no <div> descendants
    must(ids.rtList.children.every(row => !walk(row).some(n => n.tag === 'div')), '<button class="rt-item"> uses <span> phrasing children with zero <div> descendants');
    // Road Trips XSS check: renderRoadTripDetail sanitizes sources, links, and special_links
    p.renderRoadTripDetail({
      id: 'xss-trip', title: 'XSS Test Route', region: 'europe', countries: ['CH'], distance_km: 100, days: [1, 1],
      stops: [{ place: 'A', at: '46.5,8.0' }, { place: 'B', at: '46.6,8.1' }],
      sources: [{ title: 'Safe Board', url: 'https://myswitzerland.com/' }, { title: 'Evil Source', url: 'javascript:alert(1)' }],
      links: { google_maps: 'javascript:alert(1)', photos: 'data:text/html,x', osm: 'https://www.openstreetmap.org/' },
      special_links: [{ label: 'Bad Pass', url: 'javascript:alert(2)' }, { label: 'Good Pass', url: 'https://www.tcs.ch/' }],
    });
    const rtDetailLinks = walk(ids.rtDetailBody).filter(n => n.tag === 'a');
    must(rtDetailLinks.every(a => /^https?:\/\//i.test(a.href || '')), 'renderRoadTripDetail never renders non-http(s) hrefs');
    must(!walk(ids.rtDetailBody).some(n => n.id === 'rtLinkGoogle') && !walk(ids.rtDetailBody).some(n => n.id === 'rtLinkPhotos') && walk(ids.rtDetailBody).some(n => n.id === 'rtLinkOsm'), 'renderRoadTripDetail omits unsafe nav links and preserves safe ones');
    const rtSpecial0 = walk(ids.rtDetailBody).find(n => n.id === 'rtLinkSpecial-0');
    must(rtSpecial0 && rtSpecial0.href === 'https://www.tcs.ch/' && !walk(ids.rtDetailBody).some(n => n.id === 'rtLinkSpecial-1'), 'renderRoadTripDetail omits unsafe special_links and keeps safe ones');
    must(ids.rtDetailBody.text().includes('Evil Source'), 'renderRoadTripDetail renders unsafe source title as plain text');
    // 100+ item #rtShowMore pagination and keyboard focus move to first newly revealed item
    rtExtraTrips = Array.from({ length: 101 }, (_, i) => ({
      id: `extra-trip-${i}`, title: `Extra Route ${i + 1}`, mode: 'driving', region: 'europe', countries: ['NO'],
      stops: [{ place: 'Start', at: '60.0,10.0' }, { place: 'End', at: '61.0,11.0' }],
      round_trip: false, distance_km: 120 + i, days: [1, 2], best_seasons: ['summer'], suggested_month: 7,
      seasonal_notes: '', themes: ['coastal'], ev_readiness: 'high', rating: 4.0, designation: '', summary: 'Extra',
      source_ref: [], default_prices: null,
    }));
    await p.fetchRoadTrips(); await settle();
    const showMoreBtn = walk(ids.rtList).find(n => n.id === 'rtShowMore');
    must(ids.rtList.children.length === 101 && showMoreBtn && showMoreBtn.textContent.includes('5 of 5 remaining'), '105 trips paginate to 100 rows + #rtShowMore button');
    showMoreBtn.onclick();
    must(ids.rtList.children.length === 105 && !walk(ids.rtList).some(n => n.id === 'rtShowMore'), 'clicking #rtShowMore reveals remaining 5 rows');
    must(document.focused === ids.rtList.children[100], 'clicking #rtShowMore moves focus to first newly revealed item (index 100)');
    rtExtraTrips = [];
    await p.fetchRoadTrips(); await settle();
    // Driving / Cycling mode filter pills (#rtModes)
    const modeAllBtn = document.getElementById('rtMode-all'), modeDriveBtn = document.getElementById('rtMode-driving'), modeBikeBtn = document.getElementById('rtMode-cycling');
    must(modeAllBtn && modeAllBtn.attrs['aria-pressed'] === 'true' && modeDriveBtn && modeBikeBtn, '#rtModes renders All / Driving / Cycling segmented pills with aria-pressed');
    must(!modeAllBtn.hidden && !modeDriveBtn.hidden && !modeBikeBtn.hidden && modeAllBtn.getAttribute('data-rt-mode') === '' && modeAllBtn.getAttribute('data-mode') === null, '#rtModes buttons remain visible after initialization and use data-rt-mode');
    const prevCarMode = carMode;
    for (const cm of ['epa', 'preset', 'manual']) {
      carMode = cm; p.showMode();
      const panels = document.querySelectorAll('#form [data-mode]');
      must(panels.length === 3 && panels.filter(d => !d.hidden).map(d => d.dataset.mode).join(',') === cm, 'showMode() toggles only #form [data-mode] panel for ' + cm);
      must(!document.getElementById('rtMode-all').hidden && !document.getElementById('rtMode-driving').hidden && !document.getElementById('rtMode-cycling').hidden, '#rtModes buttons stay visible when switching car mode to ' + cm);
    }
    carMode = prevCarMode; p.showMode();
    modeBikeBtn.onclick(); await settle();
    must(modeBikeBtn.attrs['aria-pressed'] === 'true' && modeAllBtn.attrs['aria-pressed'] === 'false' && ids.rtList.children.length === 1 && ids.rtList.text().includes('Shimanami Kaido') && ids.rtList.text().includes('Cycling') && !ids.rtList.text().includes('EV:'), 'Cycling mode filter shows cycling rides with Cycling badge instead of EV pill');
    must(ids.rtDetailBody.text().includes('See the ride (opens in new window)') && ids.rtDetailBody.text().includes('Riding'), 'Cycling detail shows Riding KPI and See the ride heading');
    const bikeGMap = document.getElementById('rtLinkGoogle'), bikePhoto = document.getElementById('rtLinkPhotos'), bikeOsm = document.getElementById('rtLinkOsm');
    must(bikeGMap && bikeGMap.href.includes('travelmode=bicycling') && bikePhoto && bikePhoto.href.includes('Shimanami%20Kaido%20bridge') && bikeOsm && bikeOsm.href.includes('engine=fossgis_osrm_bike'), 'cycling fallback links use bicycling travelmode, photo_query, and fossgis_osrm_bike');
    modeDriveBtn.onclick(); await settle();
    must(modeDriveBtn.attrs['aria-pressed'] === 'true' && ids.rtList.children.length === 3 && ids.rtMeta.textContent === '3 of 4 drives', 'Driving mode filter shows 3 driving routes: ' + ids.rtMeta.textContent);
    modeAllBtn.onclick(); await settle();
    must(modeAllBtn.attrs['aria-pressed'] === 'true' && ids.rtList.children.length === 4, 'All mode restores all 4 routes');
    const firstRow = ids.rtList.children[0];
    must(firstRow.classList.contains('selected') && firstRow.attrs['aria-current'] === 'true', 'opening Road Trips auto-selects first matching trip');
    must(!ids.rtDetailContent.hidden && ids.rtDetailBody.text().includes(firstRow.attrs['data-trip-id'] === 'no-atlantic-ocean-road' ? 'Atlantic Ocean Road' : 'Pacific Coast Highway'), 'auto-selected trip populates #rtDetail');
    must(!ids.rtMapCredit.hidden && /id="rtMapCredit"[^>]*>[\s\S]*?openstreetmap\.org\/copyright[\s\S]*?fixthemap/.test(html), '#rtMapCredit always shows OpenStreetMap credit and fix-the-map link');
    // Selecting Big Sur loads enriched sources, stops, KPIs, map pins/polyline, external links AND special_links (target="_blank")
    const bigSurRow = ids.rtList.children.find(n => n.attrs['data-trip-id'] === 'us-pacific-coast-highway');
    bigSurRow.onclick(); await settle();
    must(bigSurRow.classList.contains('selected') && bigSurRow.attrs['aria-current'] === 'true', 'clicking Big Sur row highlights it with .selected and aria-current=true');
    must(onRtMap.pins.length === 3 && onRtMap.lines.length === 1, '#rtMap renders 3 numbered stop markers and route polyline for Big Sur');
    const detailTxt = ids.rtDetailBody.text();
    must(detailTxt.includes('Pacific Coast Highway (Big Sur)') && detailTxt.includes('1. Monterey') && detailTxt.includes('2. Big Sur') && detailTxt.includes('3. Morro Bay'), '#rtDetail shows numbered stop trail');
    must(detailTxt.includes('FHWA National Scenic Byways') && detailTxt.includes('Featured in / Sources'), '#rtDetail renders Featured in / Sources from trip.sources');
    const gMapRt = document.getElementById('rtLinkGoogle'), photoRt = document.getElementById('rtLinkPhotos'), osmRt = document.getElementById('rtLinkOsm'), specialRt = document.getElementById('rtLinkSpecial-0');
    must(gMapRt && gMapRt.target === '_blank' && photoRt && photoRt.target === '_blank' && osmRt && osmRt.target === '_blank' && specialRt && specialRt.target === '_blank' && specialRt.textContent === 'Caltrans QuickMap ↗' && specialRt.href === 'https://quickmap.dot.ca.gov/', '#rtDetail renders Google Maps, Wikimedia Commons, OSM, and special_links opening in new window');
    // Fallback links work when backend omits trip.links (mocked on Atlantic Ocean Road)
    const noRow = ids.rtList.children.find(n => n.attrs['data-trip-id'] === 'no-atlantic-ocean-road');
    noRow.onclick(); await settle();
    const gMapFallback = document.getElementById('rtLinkGoogle'), photoFallback = document.getElementById('rtLinkPhotos'), osmFallback = document.getElementById('rtLinkOsm');
    must(gMapFallback && gMapFallback.href.includes('google.com/maps/dir') && photoFallback && photoFallback.href.includes('Atlantic%20Ocean%20Road%20Norway') && osmFallback && osmFallback.href.includes('engine=fossgis_osrm_car&route='), 'client fallback builds Google Maps, photo_query Wikimedia Commons, and fossgis_osrm_car OSM links when trip.links is absent');
    // Stale async detail fetch race guard: rapid click supersedes earlier slow /api/roadtrip response
    let releaseSlowDetail = null;
    rtDetailHold = new Promise(ok => { releaseSlowDetail = ok; });
    const omRowInit = ids.rtList.children.find(n => n.attrs['data-trip-id'] === 'om-jebel-akhdar-loop');
    omRowInit.onclick();
    bigSurRow.onclick(); await settle();
    must(ids.rtDetailBody.text().includes('Pacific Coast Highway (Big Sur)'), 'newer row click renders Big Sur in #rtDetail');
    releaseSlowDetail(); await settle();
    must(ids.rtDetailBody.text().includes('Pacific Coast Highway (Big Sur)') && !ids.rtDetailBody.text().includes('Dubai to Muscat'), 'stale slow /api/roadtrip detail response does not overwrite newer selection');
    const meRegionBtn = walk(ids.rtRegions).find(n => n.id === 'rtRegionBtn-middle-east');
    const naRegionBtn = walk(ids.rtRegions).find(n => n.id === 'rtRegionBtn-north-america');
    const euRegionBtn = walk(ids.rtRegions).find(n => n.id === 'rtRegionBtn-europe');
    const allRegionBtn = walk(ids.rtRegions).find(n => n.id === 'rtRegionBtn-all');
    must(meRegionBtn && meRegionBtn.text().includes('(1)') && allRegionBtn && allRegionBtn.text().includes('(4)') && allRegionBtn.attrs['aria-pressed'] === 'true', 'hero region pills show catalog facet counts and aria-pressed');
    must(!ids.rtSeasonDate.checked, 'rtSeasonDate is unchecked by default');
    // Clicking Drive Well brand wordmark from Road Trips returns to Planner without triggering an estimate
    ids.navHome.onclick(); await settle();
    must(p.activeView === 'planner' && !ids.page.hidden && ids.roadtrips.hidden && ids.navPlanner.attrs['aria-current'] === 'page' && bodies.length === estimatesBeforeNavBack, 'navHome returns to Planner without triggering an estimate');
    ids.navRoadtrips.onclick(); await settle();
    const savedBeforeBrowse = stored['drivewell.form.v1'];
    // Search preserves focus and DOM identity of controls, and auto-selects first matching trip into #rtDetail
    const searchElBefore = ids.rtSearch, regionsElBefore = ids.rtRegions, meBtnBefore = meRegionBtn;
    ids.rtSearch.focus();
    ids.rtSearch.keyIn('Oman');
    await new Promise(r => setTimeout(r, 180)); await settle();
    must(document.focused === ids.rtSearch && document.getElementById('rtSearch') === searchElBefore && document.getElementById('rtRegions') === regionsElBefore && document.getElementById('rtRegionBtn-middle-east') === meBtnBefore, 'searching road trips keeps focus on #rtSearch and does not rebuild controls or hero region pills');
    must(ids.rtList.children.length === 1 && ids.rtList.text().includes('Dubai to Muscat') && !ids.rtClear.hidden, 'search filters #rtList to Oman trip and reveals Clear filters');
    must(ids.rtList.children[0].classList.contains('selected') && ids.rtDetailBody.text().includes('Dubai to Muscat') && ids.rtDetailBody.text().includes('↻ Round trip'), 'filtering auto-selects Oman trip and shows round-trip detail');
    // Stale async search race via Hero Region Pills: earlier slow query must not overwrite a newer query
    let releaseSlowRt = null;
    rtHold = new Promise(ok => { releaseSlowRt = ok; });
    euRegionBtn.onclick();
    ids.rtSearch.value = ''; naRegionBtn.onclick(); await settle();
    must(naRegionBtn.attrs['aria-pressed'] === 'true' && euRegionBtn.attrs['aria-pressed'] === 'false' && ids.rtList.children.length === 1 && ids.rtList.text().includes('Big Sur'), 'newer hero region pill renders Big Sur');
    releaseSlowRt(); await settle();
    must(ids.rtList.children.length === 1 && ids.rtList.text().includes('Big Sur') && ids.rtDetailBody.text().includes('Big Sur'), 'stale slow /api/roadtrips response does not overwrite newer results or detail');
    // Synced US/Metric unit toggle updates BOTH #rtList AND #rtDetail distances immediately without refetching and stays synced with Explore
    const rtFetchesBeforeUnit = asked.filter(u => u.startsWith('/api/roadtrips')).length;
    ids.rtUnitUs.onclick();
    must(ids.rtList.text().includes('147 mi') && ids.rtDetailBody.text().includes('147 mi') && ids.rtUnitUs.attrs['aria-pressed'] === 'true' && ids.labUnitUs.attrs['aria-pressed'] === 'true' && asked.filter(u => u.startsWith('/api/roadtrips')).length === rtFetchesBeforeUnit, 'US unit toggle updates list and detail distances to mi without refetching and syncs with Explore');
    ids.rtUnitMetric.onclick();
    must(ids.rtList.text().includes('237 km') && ids.rtDetailBody.text().includes('237 km') && ids.rtUnitMetric.attrs['aria-pressed'] === 'true' && ids.labUnitMetric.attrs['aria-pressed'] === 'true' && asked.filter(u => u.startsWith('/api/roadtrips')).length === rtFetchesBeforeUnit, 'Metric unit toggle updates list and detail distances to km without refetching and syncs with Explore');
    // Switching to Explore keeps the Metric toggle active and uses metric for lab requests
    // Reset #units back to default metric after the US-unit bike-marin-climb demo fixture
    ids.units.value = 'metric'; ids.units.fire('change');
    ids.navExplore.onclick(); await settle();
    must(ids.labUnitMetric.attrs['aria-pressed'] === 'true', 'Explore inherits Metric unit toggle from Road Trips');
    walk(ids.labTabs).find(n => n.id === 'labTab-speed').onclick(); await settle();
    must(exploredBody && exploredBody.lab === 'speed' && exploredBody.params.units === 'metric', 'Explore speed lab sends metric units inherited from Road Trips');
    ids.navRoadtrips.onclick(); await settle();
    // Season chip updates aria-pressed in place; Clear filters resets all filters including region pill and mode
    const winterChip = walk(ids.rtSeasons).find(n => n.id === 'rtSeason-winter');
    const anyChip = walk(ids.rtSeasons).find(n => n.id === 'rtSeason-any');
    allRegionBtn.onclick(); await settle();
    winterChip.onclick(); await settle();
    must(winterChip.attrs['aria-pressed'] === 'true' && anyChip.attrs['aria-pressed'] === 'false' && ids.rtList.children.length === 1 && ids.rtList.text().includes('Dubai to Muscat'), 'season chip filters to winter trips and updates aria-pressed');
    ids.rtClear.onclick(); await settle();
    must(anyChip.attrs['aria-pressed'] === 'true' && allRegionBtn.attrs['aria-pressed'] === 'true' && modeAllBtn.attrs['aria-pressed'] === 'true' && ids.rtClear.hidden && ids.rtList.children.length === 4, 'Clear filters resets region/season/mode/search/selects and restores all 4 routes');
    must(stored['drivewell.form.v1'] === savedBeforeBrowse, 'browsing and filtering Road Trips does not corrupt localStorage');
    // Load into Planner from #rtDetail: preserves user car & user AE price, injects OM fallback price non-destructively, sets pre-geocoded stops, round_trip, seasonal depart, marks prior result stale
    ids.navPlanner.onclick();
    must(p.activeView === 'planner' && !ids.page.hidden && ids.roadtrips.hidden, 'navPlanner returns to Planner view');
    // Set up a distinct user car, existing user AE price, and a fresh live result to confirm preservation + stale marking
    carMode = 'manual'; ids.cons.value = '31'; ids.consUnit.value = 'mpg'; p.cars.splice(1);
    p.ownPrices.splice(0, p.ownPrices.length, { where: 'AE', region: '', amount: '0.95', currency: 'USD', unit: 'L', fuel: '', need: '' });
    await p.estimate(); await settle();
    must(!p.stale && ids.stale.hidden, 'fresh estimate before loading road trip is not stale');
    const prevStopText = p.stops.map(s => s.input.value).join('|');
    ids.navRoadtrips.onclick(); await settle();
    must(!ids.roadtrips.hidden && ids.rtList.children.length === 4, 'reopening Road Trips shows catalog cleanly');
    const omRow = ids.rtList.children.find(c => c.attrs['data-trip-id'] === 'om-jebel-akhdar-loop');
    must(omRow && omRow.attrs['data-region'] === 'middle-east', 'Oman row has regional attribute');
    omRow.onclick(); await settle();
    must(ids.rtDetail.attrs['data-region'] === 'middle-east' && ids.rtDetailBody.text().includes('Dubai to Muscat & Jebel Akhdar'), 'selecting Oman row loads it into #rtDetail');
    ids.rtSeasonDate.checked = true;
    ids.rtLoadBtn.onclick(); await settle();
    must(!ids.page.hidden && ids.roadtrips.hidden && ids.explore.hidden && ids.navPlanner.attrs['aria-current'] === 'page', 'Load into Planner switches back to Planner');
    must(p.stops.length === 3 && p.stops[0].input.value === 'Dubai, UAE' && p.stops[0].place && p.stops[0].place.lat === 25.2048 && p.stops[2].place.lon === 58.3829, 'loaded road trip sets pre-geocoded stops with exact coordinates');
    must(ids.round_trip.checked === true && ids.depart.value === '2027-02-15T08:00', 'loaded road trip applies round_trip and seasonal departure date');
    must(ids.cons.value === '31' && ids.consUnit.value === 'mpg', 'loaded road trip preserves user selected car');
    must(p.ownPrices.some(x => x.where === 'AE' && x.amount === '0.95' && !x.fromRoadTrip) && p.ownPrices.some(x => x.where === 'OM' && x.amount === '0.62' && x.fromRoadTrip), 'preserves existing user AE price and injects OM fallback price tagged fromRoadTrip');
    must(p.stale && !ids.stale.hidden && ids.result.className === 'card old', 'loading road trip calls changed() and marks prior result stale');
    must(!ids.notice.hidden && ids.notice.text().includes('Dubai to Muscat & Jebel Akhdar') && ids.notice.text().includes('Oman Ministry') && ids.notice.text().includes('4WD needed'), 'confirmation banner shows title, designation, and seasonal notes');
    await new Promise(r => setTimeout(r, 340));
    must(JSON.parse(stored['drivewell.form.v1']).ownPrices.every(x => x.where !== 'OM'), 'roadtrip-injected fallback OM price is not persisted to localStorage');
    button(ids.notice, 'Undo').onclick(); await settle();
    must(p.stops.map(s => s.input.value).join('|') === prevStopText && ids.notice.hidden, 'Undo on road trip confirmation restores previous stops');
    // Loading a cycling ride switches Planner vehicle to preset="bicycle" and Undo restores user's manual car
    ids.rtSeasonDate.checked = false;
    await p.loadRoadTrip('bike-shimanami-kaido'); await settle();
    must(carMode === 'preset' && ids.preset.value === 'bicycle' && p.stops[0].input.value === 'Onomichi, Japan', 'loading cycling ride sets Planner vehicle to preset=bicycle');
    button(ids.notice, 'Undo').onclick(); await settle();
    must(carMode === 'manual' && ids.cons.value === '31' && ids.consUnit.value === 'mpg', 'Undo on cycling ride restores previous user car');
    // Road-trip Undo banner is dismissed/invalidated on subsequent edit; stale seasonal #depart resets unless manually edited or estimated
    ids.rtSeasonDate.checked = true;
    await p.loadRoadTrip('om-jebel-akhdar-loop'); await settle();
    must(!ids.notice.hidden && ids.depart.value === '2027-02-15T08:00', 'reloading road trip sets seasonal #depart and shows Undo banner');
    const staleRtUndo = button(ids.notice, 'Undo');
    ids.cons.keyIn('29');
    must(ids.notice.hidden, 'subsequent form edit dismisses road-trip Undo banner');
    await staleRtUndo.onclick(); await settle();
    must(ids.cons.value === '29' && p.stops[0].input.value === 'Dubai, UAE', 'invalidated road-trip Undo callback does not clobber post-load edits');
    // Loading a second road trip with rtSeasonDate unchecked clears stale road-trip seasonal #depart
    ids.rtSeasonDate.checked = false;
    await p.loadRoadTrip('us-pacific-coast-highway'); await settle();
    must(ids.depart.value === '' && p.stops[0].input.value === 'Monterey, CA', 'second road trip with rtSeasonDate unchecked clears stale seasonal #depart');
    // Manual #depart edit clears departFromRoadTrip and is preserved on subsequent unchecked road-trip loads
    ids.rtSeasonDate.checked = true;
    await p.loadRoadTrip('om-jebel-akhdar-loop'); await settle();
    must(ids.depart.value === '2027-02-15T08:00', 'seasonal road trip sets #depart again');
    ids.depart.keyIn('2027-06-15T09:30');
    must(ids.notice.hidden, 'editing #depart also dismisses road-trip Undo banner');
    ids.rtSeasonDate.checked = false;
    await p.loadRoadTrip('no-atlantic-ocean-road'); await settle();
    must(ids.depart.value === '2027-06-15T09:30' && p.stops[0].input.value === 'Kristiansund, Norway', 'manually typed #depart is preserved when loading a road trip with rtSeasonDate unchecked');
    // Running Estimate clears departFromRoadTrip AND dismisses Road Trip Undo banner
    ids.rtSeasonDate.checked = true;
    await p.loadRoadTrip('om-jebel-akhdar-loop'); await settle();
    must(!ids.notice.hidden, 'loading road trip shows Undo banner before Estimate');
    await p.estimate(); await settle();
    must(ids.notice.hidden, 'running Estimate dismisses road-trip Undo banner');
    ids.rtSeasonDate.checked = false;
    await p.loadRoadTrip('us-pacific-coast-highway'); await settle();
    must(ids.depart.value === '2027-02-15T08:00', 'running Estimate clears departFromRoadTrip so #depart is preserved');
    // loadDemo() also dismisses Road Trip Undo banner
    must(!ids.notice.hidden, 'loading second road trip shows Undo banner before loadDemo');
    await p.loadDemo('us-ev'); await settle();
    must(ids.notice.hidden, 'loadDemo dismisses road-trip Undo banner');
    // Public hosting hooks: default local OSM mode keeps OSM credit, full Australia hint, and zero Turnstile script
    const tsScripts = () => document.head.children.filter(n => n.tag === 'script' && String(n.src || '').includes('challenges.cloudflare.com/turnstile'));
    must(tsScripts().length === 0 && ids.turnstileBox.hidden, 'local default loads zero Turnstile script and keeps #turnstileBox hidden');
    must(ids.credit.text().includes('OpenStreetMap') && ids.credit.text().includes('Nominatim') && ids.credit.text().includes('Photon') && ids.credit.text().includes('Valhalla') && ids.credit.text().includes('OSRM') && !ids.credit.text().includes('OpenRouteService'), 'local default keeps OSM/Nominatim/Photon/Valhalla/OSRM credit: ' + ids.credit.text());
    must(ids.rtMapCredit.text().includes('OpenStreetMap') && !ids.rtMapCredit.text().includes('OpenRouteService'), 'local default keeps OSM-only #rtMapCredit');
    must(ids.priceHint.textContent.includes('Australia, and New Zealand') && !ids.priceHint.textContent.includes('Western Australia'), 'local default keeps Australia #priceHint');
    must(!('cf-turnstile-response' in bodies.at(-1)) && !('cf-turnstile-response' in compareBody) && !('cf-turnstile-response' in sentFile), 'local default never attaches cf-turnstile-response');
    // Public ORS mode (without Turnstile): updates #credit and #rtMapCredit with OpenRouteService (HeiGIT) + updates #priceHint to Western Australia
    p.applyPublicConfig({ ...CARS['/api/money'], public: true, provider: 'ors', turnstile_sitekey: '' });
    const orsLinks = walk(ids.credit).filter(n => n.tag === 'a');
    const orsLink = orsLinks.find(a => a.href === 'https://openrouteservice.org/');
    must(orsLink && orsLink.textContent.includes('OpenRouteService (HeiGIT)') && orsLink.target === '_blank' && orsLink.rel === 'noopener', 'public ORS #credit links to OpenRouteService (HeiGIT)');
    must(orsLinks.some(a => a.href === 'https://www.openstreetmap.org/copyright') && orsLinks.some(a => a.href === 'https://www.openstreetmap.org/fixthemap'), 'public ORS #credit keeps OpenStreetMap copyright and Report a map issue links');
    must(ids.credit.text().includes('ODbL') && !ids.credit.text().includes('Nominatim') && !ids.credit.text().includes('OSRM'), 'public ORS #credit replaces Nominatim/OSRM with OpenRouteService');
    must(walk(ids.rtMapCredit).some(a => a.tag === 'a' && a.href === 'https://openrouteservice.org/') && walk(ids.rtMapCredit).some(a => a.tag === 'a' && a.href === 'https://www.openstreetmap.org/copyright'), 'public ORS #rtMapCredit attributes OpenRouteService and OpenStreetMap');
    must(ids.priceHint.textContent === 'Prices are looked up for the US, Canada, EU, UK, Western Australia, and New Zealand. Override the whole trip, a country, or a specific US/Australian state or Canadian province.', 'public mode updates #priceHint to Western Australia: ' + ids.priceHint.textContent);
    must(tsScripts().length === 0 && ids.turnstileBox.hidden, 'empty turnstile_sitekey still loads zero Turnstile script');
    // Public mode with Turnstile sitekey: lazy script injection, explicit render, token attachment, and single-use reset
    p.applyPublicConfig({ ...CARS['/api/money'], public: true, provider: 'ors', turnstile_sitekey: '0x4AAAAAAA_test_key' });
    must(!ids.turnstileBox.hidden && tsScripts().length === 1, 'non-empty turnstile_sitekey unhides #turnstileBox and injects one Turnstile script');
    const tsScript = tsScripts()[0];
    must(tsScript.src === 'https://challenges.cloudflare.com/turnstile/v0/api.js?render=explicit&onload=__dwTurnstileReady' && tsScript.async && tsScript.defer && typeof win.__dwTurnstileReady === 'function', 'Turnstile script uses explicit render with onload callback and async/defer');
    let renderCall = null, renderCount = 0, readyCount = 0;
    const resetCalls = [];
    win.turnstile = {
      ready() { readyCount++; throw new Error('turnstile.ready must not be called with async/defer'); },
      render(container, opts) { renderCount++; renderCall = { container, opts }; return 'wid-42'; },
      reset(id) { resetCalls.push(id); },
    };
    win.__dwTurnstileReady();
    tsScript.onload();
    must(readyCount === 0 && renderCount === 1 && renderCall && renderCall.container === ids.turnstileBox && renderCall.opts.sitekey === '0x4AAAAAAA_test_key' && renderCall.opts.theme === 'auto' && p.turnstileWidgetId === 'wid-42', 'Turnstile onload callback renders explicit widget directly once without calling turnstile.ready and retains widget id');
    renderCall.opts.callback('tok-exp');
    must(p.turnstileToken === 'tok-exp' && p.turnstileErrorCode === '', 'Turnstile callback stores token');
    renderCall.opts['expired-callback']();
    must(p.turnstileToken === '', 'expired-callback clears token');
    renderCall.opts.callback('tok-err');
    renderCall.opts['error-callback']('110200');
    must(p.turnstileToken === '' && p.turnstileErrorCode === '110200', 'error-callback clears token and records Turnstile error code');
    // Empty token + Turnstile error code fails immediately without sending a doomed POST or resetting the widget
    let tsErr = null, tsScrolled = 0;
    const savedTsScroll = ids.turnstileBox.scrollIntoView;
    ids.turnstileBox.scrollIntoView = () => { tsScrolled++; };
    ids.turnstileBox.hidden = true;
    const bodiesBeforeTsErr = bodies.length;
    try { await p.estimate(); } catch (e) { tsErr = e; }
    await settle();
    must(tsErr && tsErr.message === 'Security check failed to load (Turnstile code 110200). Verify the domain in Cloudflare Turnstile settings or reload the page.', 'Turnstile error code shows clear domain/reload message: ' + (tsErr && tsErr.message));
    must(bodies.length === bodiesBeforeTsErr && resetCalls.length === 0 && !ids.turnstileBox.hidden && tsScrolled === 1, 'Turnstile error code avoids doomed POST, keeps widget un-reset, and reveals #turnstileBox');
    await p.report(tsErr, () => {});
    must(ids.status.textContent === tsErr.message, 'report surfaces Turnstile error code message in #status');
    // Empty token without error code waits briefly then prompts user without resetting widget
    renderCall.opts.callback('tok-clear-err');
    renderCall.opts['expired-callback']();
    ids.turnstileBox.hidden = true;
    let waitErr = null;
    try { await p.ensureTurnstileToken(15); } catch (e) { waitErr = e; }
    must(waitErr && waitErr.message === 'Please complete the quick security check below Estimate, then try again.' && !ids.turnstileBox.hidden && resetCalls.length === 0, 'empty token without error code prompts user and keeps widget un-reset');
    // Aborting while waiting for token cancels immediately
    const waitAc = new AbortController();
    let abortErr = null;
    setTimeout(() => waitAc.abort(), 5);
    try { await p.ensureTurnstileToken(5000, waitAc.signal); } catch (e) { abortErr = e; }
    must(abortErr && abortErr.cancelled === true && resetCalls.length === 0, 'aborting while waiting for Turnstile token cancels cleanly');
    ids.turnstileBox.scrollIntoView = savedTsScroll;
    // Wait-for-token resolves immediately when token arrives asynchronously before POST
    setTimeout(() => renderCall.opts.callback('tok-async-1'), 15);
    await p.estimate(); await settle();
    must(bodies.at(-1)['cf-turnstile-response'] === 'tok-async-1' && p.turnstileToken === '' && resetCalls.length === 1 && resetCalls[0] === 'wid-42', 'async Turnstile token resolves before POST and resets widget');
    // /api/estimate attaches token and resets single-use widget
    renderCall.opts.callback('tok-est-1');
    await p.estimate(); await settle();
    must(bodies.at(-1)['cf-turnstile-response'] === 'tok-est-1' && p.turnstileToken === '' && resetCalls.length === 2 && resetCalls[1] === 'wid-42', '/api/estimate attaches cf-turnstile-response and resets widget');
    // /api/compare attaches token and resets single-use widget
    ids.addCar.onclick(); await settle();
    carMode = 'manual'; ids.cons.value = '17'; ids.consUnit.value = 'kwh100km';
    renderCall.opts.callback('tok-cmp-2');
    await p.compareCars(); await settle();
    must(compareBody['cf-turnstile-response'] === 'tok-cmp-2' && p.turnstileToken === '' && resetCalls.length === 3, '/api/compare attaches cf-turnstile-response and resets widget');
    // /api/import attaches token and resets single-use widget
    opened = { kind: 'stops', notes: [], trip: { stops: [{ place: 'Paris, FR' }, { place: 'Lyon, FR' }] } };
    renderCall.opts.callback('tok-imp-3');
    await p.readFile('list.txt', new Uint8Array([80, 97, 114, 105, 115])); await settle();
    must(sentFile['cf-turnstile-response'] === 'tok-imp-3' && p.turnstileToken === '' && resetCalls.length === 4, '/api/import attaches cf-turnstile-response and resets widget');
    // Non-protected endpoint (/api/export) does NOT attach token or reset widget
    renderCall.opts.callback('tok-keep');
    const savedExported = exported;
    await p.saveResult('summary'); await settle();
    exported = savedExported;
    must(!('cf-turnstile-response' in exportedResult) && p.turnstileToken === 'tok-keep' && resetCalls.length === 4, 'non-protected /api/export neither attaches token nor resets Turnstile');
    // Switching back to local config disables Turnstile and restores OSM credit + Australia hint
    p.applyPublicConfig({ ...CARS['/api/money'], public: false, provider: 'osm', turnstile_sitekey: '' });
    must(ids.turnstileBox.hidden && p.turnstileToken === '' && ids.credit.text().includes('Nominatim') && !ids.priceHint.textContent.includes('Western Australia'), 'clearing public config restores local defaults');
    // Theme adapter & parent site back-link hooks: hidden by default in standalone Drive Well
    must(ids.parentLink.hidden && ids.themeToggle.hidden, 'standalone default keeps #parentLink and #themeToggle hidden');
    p.applyPublicConfig({ ...CARS['/api/money'], parent_url: 'https://benchwork.ca', parent_name: 'benchwork.ca' });
    must(!ids.parentLink.hidden && ids.parentLink.href === 'https://benchwork.ca' && ids.parentLink.textContent === '\u2190 benchwork.ca', '#parentLink renders validated host back-link');
    p.applyPublicConfig({ ...CARS['/api/money'], parent_url: 'https://benchwork.ca/tools', parent_name: '' });
    must(!ids.parentLink.hidden && ids.parentLink.href === 'https://benchwork.ca/tools' && ids.parentLink.textContent === '\u2190 benchwork.ca', '#parentLink falls back to hostname when parent_name is empty');
    p.applyPublicConfig({ ...CARS['/api/money'], parent_url: 'javascript:alert(1)', parent_name: 'Bad' });
    must(ids.parentLink.hidden, 'unsafe parent_url keeps #parentLink hidden');
    p.applyPublicConfig({ ...CARS['/api/money'], parent_url: '', parent_name: '' });
    must(ids.parentLink.hidden, 'empty parent_url hides #parentLink');
    // Theme toggle unhides only when themeAdapter is active, toggles data-theme and persists drivewell-theme
    document.documentElement.dataset.themeAdapter = 'benchwork';
    p.syncThemeToggle();
    must(!ids.themeToggle.hidden && ids.themeToggle.getAttribute('aria-pressed') === 'false', '#themeToggle unhides when themeAdapter is active');
    ids.themeToggle.onclick();
    must(document.documentElement.getAttribute('data-theme') === 'dark' && stored['drivewell-theme'] === 'dark' && ids.themeToggle.getAttribute('aria-pressed') === 'true', '#themeToggle flips light to dark and saves drivewell-theme');
    ids.themeToggle.onclick();
    must(document.documentElement.getAttribute('data-theme') === 'light' && stored['drivewell-theme'] === 'light' && ids.themeToggle.getAttribute('aria-pressed') === 'false', '#themeToggle flips dark to light and saves drivewell-theme');
    // System dark preference without explicit data-theme flips dark -> light on first click
    document.documentElement.removeAttribute('data-theme');
    win.matchMedia = q => ({ matches: q === '(prefers-color-scheme: dark)' });
    p.syncThemeToggle();
    must(ids.themeToggle.getAttribute('aria-pressed') === 'true', '#themeToggle reflects system dark preference');
    ids.themeToggle.onclick();
    must(document.documentElement.getAttribute('data-theme') === 'light' && stored['drivewell-theme'] === 'light' && ids.themeToggle.getAttribute('aria-pressed') === 'false', '#themeToggle flips system dark to explicit light');
    delete win.matchMedia;
    delete document.documentElement.dataset.themeAdapter;
    document.documentElement.removeAttribute('data-theme');
    p.syncThemeToggle();
    p.syncFullscreenButton();
    must(ids.themeToggle.hidden && ids.fullscreenBtn.hidden, 'clearing themeAdapter hides #themeToggle and #fullscreenBtn');
    // Fullscreen button: standalone themed toggle (CSS fallback + Escape)
    document.documentElement.dataset.themeAdapter = 'benchwork';
    p.syncFullscreenButton();
    must(!ids.fullscreenBtn.hidden, '#fullscreenBtn unhides when themeAdapter is active');
    ids.fullscreenBtn.onclick();
    must(document.documentElement.classList.contains('dw-fullscreen') && ids.fullscreenBtn.getAttribute('aria-pressed') === 'true' && ids.fullscreenLabel.textContent === 'Exit full screen' && p.fullscreenActive, 'standalone #fullscreenBtn toggles dw-fullscreen fallback');
    document.on.keydown({ key: 'Escape' });
    must(!document.documentElement.classList.contains('dw-fullscreen') && ids.fullscreenBtn.getAttribute('aria-pressed') === 'false' && ids.fullscreenLabel.textContent === 'Full screen' && !p.fullscreenActive, 'Escape exits standalone dw-fullscreen fallback');
    // Origin checks for postMessage bridge
    must(p.allowedParentOrigin('https://benchwork.ca') && p.allowedParentOrigin('https://www.benchwork.ca') && p.allowedParentOrigin('http://localhost:4321') && p.allowedParentOrigin('http://127.0.0.1:8000'), 'allowedParentOrigin accepts trusted Benchwork and localhost origins');
    must(!p.allowedParentOrigin('https://evil.example') && !p.allowedParentOrigin('https://benchwork.ca.evil.com') && !p.allowedParentOrigin('http://localhost.evil.com') && !p.allowedParentOrigin('null') && !p.allowedParentOrigin(''), 'allowedParentOrigin rejects untrusted origins');
    // Embedded mode: hides #parentLink/#themeToggle, shows #fullscreenBtn, bridges postMessage safely
    const posted = [];
    win.parent = { postMessage(msg, target){ posted.push({ msg, target }); } };
    document.referrer = 'https://benchwork.ca/tools/drivewell';
    document.documentElement.setAttribute('data-embed', '1');
    p.applyPublicConfig({ ...CARS['/api/money'], parent_url: 'https://benchwork.ca', parent_name: 'benchwork.ca' });
    must(ids.parentLink.hidden && ids.themeToggle.hidden && !ids.fullscreenBtn.hidden, 'embedded mode hides #parentLink and #themeToggle while showing #fullscreenBtn');
    // Click #fullscreenBtn posts drivewell:fullscreen-toggle to verified referrer origin
    ids.fullscreenBtn.onclick();
    must(posted.length === 1 && posted[0].msg.type === 'drivewell:fullscreen-toggle' && posted[0].target === 'https://benchwork.ca', 'embedded #fullscreenBtn posts drivewell:fullscreen-toggle to parent origin');
    // Parent reply drivewell:fullscreen active=true updates label, aria-pressed, and triggers resize
    const resizeBefore = winResizeCount;
    win.dispatchEvent({ type: 'message', origin: 'https://benchwork.ca', data: { type: 'drivewell:fullscreen', active: true } });
    must(p.fullscreenActive && ids.fullscreenBtn.getAttribute('aria-pressed') === 'true' && ids.fullscreenLabel.textContent === 'Exit full screen' && ids.fullscreenBtn.title === 'Exit full screen' && winResizeCount > resizeBefore, 'drivewell:fullscreen active=true updates #fullscreenBtn UI and triggers resize');
    // Escape while menu is open closes menu without exiting fullscreen
    ids.saveMenu.open = true;
    document.on.keydown({ key: 'Escape' });
    must(!ids.saveMenu.open && posted.length === 1, 'Escape closes open menu without posting fullscreen-set');
    // Escape with no modal/menu open posts drivewell:fullscreen-set active=false
    document.on.keydown({ key: 'Escape' });
    must(posted.length === 2 && posted[1].msg.type === 'drivewell:fullscreen-set' && posted[1].msg.active === false && posted[1].target === 'https://benchwork.ca', 'Escape in embedded fullscreen posts drivewell:fullscreen-set active=false');
    // Parent reply drivewell:fullscreen active=false restores button state
    win.dispatchEvent({ type: 'message', origin: 'https://benchwork.ca', data: { type: 'drivewell:fullscreen', active: false } });
    must(!p.fullscreenActive && ids.fullscreenBtn.getAttribute('aria-pressed') === 'false' && ids.fullscreenLabel.textContent === 'Full screen', 'drivewell:fullscreen active=false resets #fullscreenBtn UI');
    // Parent drivewell:theme syncs data-theme
    win.dispatchEvent({ type: 'message', origin: 'https://benchwork.ca', data: { type: 'drivewell:theme', theme: 'dark' } });
    must(document.documentElement.getAttribute('data-theme') === 'dark' && ids.themeToggle.getAttribute('aria-pressed') === 'true', 'drivewell:theme dark sets data-theme="dark"');
    win.dispatchEvent({ type: 'message', origin: 'https://benchwork.ca', data: { type: 'drivewell:theme', theme: 'light' } });
    must(document.documentElement.getAttribute('data-theme') === 'light' && ids.themeToggle.getAttribute('aria-pressed') === 'false', 'drivewell:theme light sets data-theme="light"');
    // Untrusted origin messages are strictly ignored
    win.dispatchEvent({ type: 'message', origin: 'https://evil.example', data: { type: 'drivewell:theme', theme: 'dark' } });
    win.dispatchEvent({ type: 'message', origin: 'https://evil.example', data: { type: 'drivewell:fullscreen', active: true } });
    must(document.documentElement.getAttribute('data-theme') === 'light' && !p.fullscreenActive && ids.fullscreenBtn.getAttribute('aria-pressed') === 'false', 'postMessage from untrusted origin is strictly ignored');
    // Clean up embedded test state
    delete win.parent;
    delete document.referrer;
    document.documentElement.removeAttribute('data-embed');
    delete document.documentElement.dataset.embed;
    delete document.documentElement.dataset.themeAdapter;
    document.documentElement.removeAttribute('data-theme');
    p.applyPublicConfig(CARS['/api/money']);
    console.log(JSON.stringify(exported)); process.exit(0);
  }
  if (ordering) {
    const find = (tag, has) => { const hit = walk(ids.result).find(n => n.tag === tag && (n.text() + (n.placeholder || '')).includes(has)); must(hit, `no ${tag} with ${has}`); return hit; };
    const settle = async () => { for (let i = 0; i < 6; i++) await wait(); }, order = JSON.parse(fs.readFileSync(answers[1]));
    document.head.children.find(n => n.tag === 'script').onload();
    for (const n of [2, 3, 4]) ids.addStop.onclick();
    p.stops.forEach((s, i) => { s.input.value = 'town' + i; }); carMode = 'manual'; ids.cons.value = '30'; ids.consUnit.value = 'mpg'; ids.temp_on.checked = true; ids.ferries.checked = true;
    await p.estimate(); await settle();
    must(bodies[0].no_ferries === false && !bodies[0].stop_time, 'ferries allowed, no stop times: ' + JSON.stringify(bodies[0]));
    const time = walk(ids.result).filter(n => n.tag === 'input' && n.placeholder === 'e.g. 45min or 2h');
    must(time.length === 3, 'a time for each stop on the way: ' + time.length);
    time[1].value = '2h'; time[1].onchange(); await settle();
    must(bodies.at(-1).stop_time.join() === '3=2h', 'stop time is sent: ' + bodies.at(-1).stop_time);
    const tolls = walk(ids.result).filter(n => n.tag === 'input' && n.type === 'number')[0]; tolls.value = '7.5'; tolls.fire('keydown', { key: 'Enter' }); await settle();
    must(bodies.at(-1).tolls === '7.5', 'Enter on tolls input triggers redo');
    // aborting optimize stop ordering via a failing estimate re-enables the button
    hang = true; const optBtn = find('button', 'Optimize stop ordering'); optBtn.onclick(); await settle();
    must(optBtn.disabled, 'optimize button disabled while running');
    const savedCons = ids.cons.value; ids.cons.value = '';
    await p.estimate().catch(() => {});
    must(!optBtn.disabled, 'aborting optimize re-enables button even when estimate fails validation');
    ids.cons.value = savedCons; hang = false;
    busy = true; find('button', 'Optimize stop ordering').onclick(); await settle();
    must(ids.result.text().includes('another one is running'), 'says when another search is running');
    busy = false; find('button', 'Optimize stop ordering').onclick(); await settle();
    must(orderBody.optimize_stops === 'cost' && orderBody.stop_time.join() === '3=2h', 'asks with the same settings');
    must(ids.result.text().includes('This order saves') && ids.result.text().includes('Best found'), 'shows the comparison: ' + ids.result.text());
    // orderResult singular EV dropped-stop wording
    const evDrop = p.orderResult(JSON.parse(fs.readFileSync(answers[0])), { ...order, electric: true, fills_dropped: 1 }).text();
    must(evDrop.includes("1 of your charging stops doesn't fit"), 'orderResult uses singular EV wording: ' + evDrop);
    // useOrder rejects applying old order after round_trip changes
    ids.round_trip.checked = true;
    await p.useOrder(order);
    must(ids.round_trip.attrs['aria-invalid'] === 'true', 'useOrder guards against round_trip toggle');
    ids.round_trip.checked = false;
    const was = p.stops.slice(); find('button', 'Use this order').onclick(); await settle();
    must(p.stops.every((s, i) => s === was[order.best.order[i]]) && ids.stops.children.every((row, i) => row === p.stops[i].row), 'the stops are put in the new order');
    must(bodies.at(-1).stop_time.join() === `${order.best.order.indexOf(2) + 1}=2h` && !bodies.at(-1).tolls, 'its time moves with the stop, tolls are cleared: ' + JSON.stringify(bodies.at(-1)));
    must(onMap.pins.length === 5 && !/\[object|undefined|NaN/.test(ids.result.text()), 'the map and the text are right: ' + onMap.pins.length + (ids.result.text().match(/.{40}(\[object|undefined|NaN).{40}/) || [''])[0]);
    must(!('cf-turnstile-response' in orderBody), 'local /api/optimize omits cf-turnstile-response');
    // Turnstile attaches token to /api/optimize and resets single-use widget
    let optRender = null;
    const optResets = [];
    win.turnstile = { ready() { throw new Error('turnstile.ready must not be called with async/defer'); }, render(box, opts) { optRender = opts; return 'wid-opt'; }, reset(id) { optResets.push(id); } };
    p.applyPublicConfig({ ...CARS['/api/money'], public: true, provider: 'ors', turnstile_sitekey: '0x4AAAAAAA_opt_key' });
    optRender.callback('tok-opt-1');
    find('button', 'Optimize stop ordering').onclick(); await settle();
    must(orderBody['cf-turnstile-response'] === 'tok-opt-1' && p.turnstileToken === '' && optResets.length === 1 && optResets[0] === 'wid-opt', '/api/optimize attaches cf-turnstile-response and resets widget');
    console.log('order ok'); return;
  }
  if (withMap) {
    // the car: lists, then quick search with the arrow keys
    const later = ms => new Promise(r => setTimeout(r, ms)), menus = () => ['year', 'make', 'model', 'variant'].map(k => ids[k].value).join('|');
    must(ids.year.children.length === 3 && !ids.year.disabled, 'the years are listed before any map has loaded');
    ids.year.value = '2020'; ids.year.onchange(); await wait();
    must(ids.make.children.length === 3 && !ids.make.disabled, 'choosing a year lists the makes');
    ids.make.value = 'BMW'; ids.make.onchange(); await wait();
    must(ids.model.children.length === 3 && !ids.model.disabled, 'choosing a make lists the models');
    const car = ids.carSearch, cars = car.parentElement.children[0];
    car.keyIn('civic'); await later(160);
    must(!cars.hidden && cars.children.length === 2 && cars.children[0].text().includes('2020 Honda Civic 4Dr'), 'cars are suggested while typing');
    must(car.attrs['aria-autocomplete'] === 'list' && car.attrs['aria-controls'] === cars.id && cars.attrs['aria-label'] === 'Suggestions', 'combobox and listbox ARIA attributes set');
    car.fire('keydown', { key: 'ArrowDown' });
    must(car.attrs['aria-activedescendant'] === cars.children[0].id, 'aria-activedescendant tracks highlighted option');
    const enter = car.fire('keydown', { key: 'Enter' }); await wait();
    must(enter.defaultPrevented && cars.hidden && menus().startsWith('2020|Honda|Civic 4Dr'), 'a suggestion fills the lists: ' + menus());
    must(ids.variant.children.length === 3 && ids.carHint.textContent.includes('pick the variant'), 'asks for the variant');
    // setCar clears #carSearch when make is cleared; #browse updates aria-expanded
    ids.browse.onclick(); must(ids.browse.attrs['aria-expanded'] === 'true', 'browse updates aria-expanded');
    ids.browse.onclick(); must(ids.browse.attrs['aria-expanded'] === 'false', 'browse toggles aria-expanded off');
    ids.make.value = ''; ids.make.onchange(); await wait();
    must(ids.carSearch.value === '', 'clearing make clears stale carSearch text');
    ids.year.value = '2026'; ids.make.value = 'Honda'; ids.make.onchange();      // slow answer...
    ids.make.value = 'BMW'; ids.make.onchange(); await later(60);               // ...overtaken by a newer choice
    must(ids.model.children.length === 3 && ids.make.value === 'BMW', 'a late list does not replace a newer one');
    document.head.children.find(n => n.tag === 'script').onload();      // now the map arrives
    must(credits.includes('openstreetmap.org/copyright') && credits.includes('fixthemap') && tileUrl.startsWith('https://tile.openstreetmap.org/{z}'), 'the map credits OpenStreetMap');
    // addresses while typing
    const first = p.stops[0], list = first.row.children[0].children.at(-1), count = () => asked.filter(x => x.startsWith('/api/suggest')).length;
    must(first.find.attrs['aria-label'] === 'Find start 1', 'Find button has contextual aria-label');
    first.input.keyIn('10 d'); first.input.keyIn('10 do'); first.input.keyIn('10 downing'); await later(580);
    must(count() === 1 && list.children.length === 2, 'one look-up per pause, not per key: ' + count());
    list.children[1].onclick();      // screen-reader click activation
    must(first.place.lat === 52 && first.input.value === '10 downing Street, Town 2' && list.hidden, 'a suggestion sets the exact point via onclick');
    first.input.keyIn('outage road'); await later(580);
    must(first.found.textContent.includes('Press Find') && list.hidden, 'says so when suggestions fail');
    first.input.keyIn('20 oak'); first.input.fire('keydown', { key: 'Escape' }); await later(580);
    must(list.hidden, 'Escape cancels'); first.input.keyIn('');
    // suggest() ignores input events when another element holds focus
    const beforeUnfocused = count();
    document.activeElement = ids.go;
    first.input.keyIn('30 elm street'); await later(580);
    must(list.hidden && count() === beforeUnfocused, 'suggest ignores input on unfocused element');
    delete document.activeElement;
    first.input.keyIn('');
    const [a, b] = p.stops;
    a.input.value = '12 main st'; a.find.onclick(); await wait();      // search, then choose from the list
    must(a.choices.children.length === 2 && !a.place, 'should offer both matches');
    a.choices.children[0].fire('keydown', { key: 'Escape' });
    must(!a.choices.children.length && document.focused === a.input, 'Escape dismisses Find choices and restores focus');
    a.find.onclick(); await wait();
    a.choices.children[1].onclick();
    must(a.place.lat === 42 && a.input.value.endsWith('Town 2') && onMap.pins.length === 1, 'chosen match is used');
    b.pin.onclick(); onMap.click({ latlng: point(44.5, -72.25) }); await wait();      // the pin button, then a click
    must(b.place.lat === 44.5 && b.input.value === 'Near 44.500000' && !onMap.popup, 'click sets the armed stop');
    onMap.click({ latlng: point(43, -71) }); await wait();      // a click with nothing armed asks what it is for
    const [where, , add] = onMap.popup.children;
    must(where.textContent === 'Near 43.000000' && p.stops.length === 2, 'popup shows the address');
    add.onclick(); await wait();
    must(p.stops.length === 3 && p.stops[1].place.lat === 43 && p.stops[2] === b, 'the new stop goes before the destination');
    must(ids.stops.children[1] === p.stops[1].row && onMap.pins.length === 3, 'rows follow the same order');
    onMap.pins[2].at = [44.75, -72.5]; onMap.pins[2].drop(); await wait();      // drag the destination
    must(b.place.lat === 44.75 && b.input.value === 'Near 44.750000', 'dragging moves the stop');
    a.input.value = 'elsewhere'; a.input.oninput();
    must(!a.place && onMap.pins.length === 2, 'typing drops the old point');
    a.find.onclick(); a.input.value = 'changed'; a.input.oninput(); await wait();
    must(!a.choices.children.length, 'a late answer for old text is ignored');
    p.stops[1].remove.onclick(); must(p.stops.length === 2 && ids.stops.children.length === 2, 'remove');
    a.input.value = 'Boston, MA'; carMode = 'manual'; ids.cons.value = '16'; ids.consUnit.value = 'kwh100km'; ids.temp_on.checked = true;
    await p.estimate();
    must(bodies[0].stops[0] === 'Boston, MA' && bodies[0].stops[1] === '44.750000,-72.500000', 'exact points are sent: ' + bodies[0].stops);
    must(a.place && a.input.value === 'Boston, MA' && a.found.textContent.startsWith('Using '), 'shows which address was used');
    must(onMap.lines.some(x => x.pts) && onMap.pins.length === 2, 'route and pins drawn');
    // the results: pick a station from the list, change its amount and charger, choose a grade, remove the stop
    const find = (tag, has) => { const hit = walk(ids.result).findLast(n => n.tag === tag && (tag === 'select' ? n.children.some(o => o.text().includes(has)) : n.textContent.includes(has))); must(hit, `no ${tag} with ${has}`); return hit; };
    const sent = async act => { act(); await wait(); await wait(); return bodies.at(-1); }, choose = (s, v) => () => { s.value = v; s.onchange(); };
    // pickFrom never emits empty id="" and <details> open state persists across redo()
    must(!walk(ids.result).some(n => n.tag === 'select' && n.id === ''), 'pickFrom never assigns empty id=""');
    const findAddDetails = () => walk(ids.result).find(n => n.tag === 'details' && n.children[0] && n.children[0].textContent.includes('Add a charging stop'));
    findAddDetails().children[0].onclick();
    document.focused = null;
    let body = await sent(() => find('button', 'List chargers').onclick());
    must(body.stations === 'all' && !body.fill.length, 'asks for the stations');
    must(findAddDetails().open, 'Add a charging stop details stays open across redo()');
    must(document.focused && document.focused.id === 'fill-station', 'List chargers restores focus to #fill-station after redo(): ' + (document.focused && document.focused.id));
    const spots = onMap.lines.filter(x => x.click); must(spots.length > 3, 'stations are on the map');
    body = await sent(choose(find('select', 'Choose…'), 'node/3'));
    must(body.fill.join() === 'node/3=auto', 'adds the chosen station: ' + body.fill);
    body = await sent(choose(find('select', 'enough for the trip'), 'to 80%'));
    must(body.fill.join() === 'node/3=to 80%', 'changes the amount: ' + body.fill);
    body = await sent(choose(find('select', '350 kW'), '50'));
    must(body.fill.join() === 'node/3=to 80%;50kW', 'changes the charger speed: ' + body.fill);
    body = await sent(choose(find('select', '150 kW or more'), '150'));
    must(body.min_charger_kw === '150' && body.fill.length === 1, 'keeps the stops when a setting changes');
    document.focused = null;
    const otherStops = walk(ids.result).find(n => n.id === 'own-suggest');
    must(otherStops, 'Other stops select has stable id #own-suggest');
    await sent(choose(otherStops, 'no'));
    must(document.focused && document.focused.id === 'own-suggest', 'Other stops preserves focus across redo()');
    await sent(choose(walk(ids.result).find(n => n.id === 'own-suggest'), 'yes'));
    failNext = true; await sent(choose(find('select', '350 kW'), '7'));
    must(ids.status.textContent === 'no such luck' && p.prefs.min_charger_kw === '150', 'says why a change failed');
    document.focused = null;
    body = await sent(() => find('button', 'Remove').onclick());
    must(!body.fill.length, 'the failed change was undone, and the stop is removed');
    must(document.focused && /^(fill-\d+-summary|stops-add-summary|sec-stops-summary)$/.test(document.focused.id), 'Remove moves focus to fallback summary instead of body: ' + (document.focused && document.focused.id));
    spots[0].click(); body = await sent(() => onMap.popup.children.at(-1).onclick());
    must(body.fill.length === 1 && body.fill[0].startsWith('node/'), 'a station on the map can be chosen');
    failNext = { error: 'No price for DE.', needs_price: true, places: ['BY', 'BE'].map(region => ({ country: 'DE', region, unit: 'L', currency: 'EUR', fuel: 'gasoline' })) };
    ids.form.onsubmit({ preventDefault(){} }); await wait(); await wait(); must(ids.moneyBox.open && p.ownPrices.length === 1 && p.ownPrices[0].where === 'DE' && p.ownPrices[0].currency === 'EUR', 'asks for the missing price once: ' + JSON.stringify(p.ownPrices.map(x => x.where)));
    b.input.value = 'Elsewhere'; b.input.oninput(); await p.estimate();
    must(!bodies.at(-1).fill.length && ids.status.textContent.includes('route changed'), 'stops are dropped with their route');
    // a slow estimate: what it is doing is shown, and Cancel keeps the old result
    const shown = ids.result.text(); hang = true; const slow = p.estimate().then(() => 'finished', e => e.message); await wait(); await wait();
    must(ids.status.textContent.startsWith("Reading the roads' details, 1 of 2…") && !ids.stop.hidden && ids.go.disabled, 'shows progress: ' + ids.status.textContent);
    ids.stop.onclick(); must(await slow === 'Cancelled.' && ids.stop.hidden && !ids.go.disabled && ids.result.text() === shown, 'can be cancelled');
    hang = false; await p.estimate(); must(ids.status.textContent === '', 'and started again');
    // EV regional table title and Escape cancelling arm()
    must(ids.result.text().includes('Charging by country / state'), 'EV regional table uses Charging title');
    b.pin.onclick(); must(ids.mapCard.className === 'card picking', 'armed on pin click');
    document.on.keydown({ key: 'Escape' }); must(ids.mapCard.className === 'card', 'Escape cancels arm');
    // offer() hides Charge here when result is stale
    ids.max_speed.keyIn('60mph');
    onMap.click({ latlng: point(43, -71) }); await wait();
    must(!onMap.popup.children.some(n => n.textContent === 'Charge here'), 'offer hides Charge here when stale');
    // drawMap handles empty geometry without crashing
    p.drawMap({ stops: [], geometry: [], fills: [], stations: [], tank: { unit: 'kWh' } }, [], []);
    // switching EV -> gas keeps tolls; usualUnit tracks active single car even with stale last; toggling ferries clears tolls
    ids.max_speed.keyIn(''); await p.estimate(); p.prefs.own.tolls = '15';
    must(p.usualUnit('DE') === 'kWh', 'single-car EV usualUnit is kWh');
    ids.consUnit.value = 'mpg'; ids.cons.value = '30';
    must(p.usualUnit('US') === 'gal' && p.usualUnit('DE') === 'L', 'single-car usualUnit follows active gas car despite stale EV last');
    await p.estimate();
    must(p.prefs.own.tolls === '15' && !ids.status.textContent.includes('route changed'), 'switching EV to gas keeps tolls');
    ids.consUnit.value = 'kwh100km';
    must(p.usualUnit('US') === 'kWh', 'single-car usualUnit follows active EV despite stale gas last');
    ids.consUnit.value = 'mpg';
    // gradesSection Use button and Compare with fuel in (#own-home) keep focus across redo()
    const gradeRes = JSON.parse(fs.readFileSync(answers[0]));
    gradeRes.grades = [{ country: 'US', home: 'US', rows: [
      { id: 'US-87', name: 'Regular', octane: '87 AKI', blend: 'E10', fits: true, advice: 'ok', chosen: true },
      { id: 'US-91', name: 'Premium', octane: '91 AKI', blend: 'E10', fits: true, advice: 'ok', chosen: false },
    ] }];
    p.render(gradeRes);
    const homeSel = walk(ids.result).find(n => n.id === 'own-home');
    const useBtn = walk(ids.result).find(n => n.id === 'grade-US-US-91');
    must(homeSel && useBtn, 'gradesSection assigns stable ids #own-home and #grade-US-US-91');
    ids.ferries.checked = !ids.ferries.checked; await p.estimate();
    must(!p.prefs.own.tolls && ids.status.textContent.includes('route changed'), 'toggling ferries clears old route plan');
    // Vehicle load controls: kg -> lb -> st conversion, flat load mode, and commute results panel
    ids.load_mode.value = 'people'; ids.load_unit.value = 'kg'; p.showLoad();
    ids.passengers.value = '3'; ids.passenger_weight.value = '75'; ids.cargo.value = '40';
    let lo = p.loadOptions();
    must(lo.passengers === '3' && lo.passenger_weight === '75kg' && lo.cargo === '40kg' && !lo.payload, 'people loadOptions sends kg units');
    ids.load_unit.value = 'st'; ids.load_unit.fire('change');
    lo = p.loadOptions();
    must(lo.passenger_weight.endsWith('st') && lo.cargo.endsWith('st'), 'switching load_unit to st converts and sends stone');
    ids.load_mode.value = 'flat'; ids.load_mode.fire('change'); ids.payload.value = '35';
    lo = p.loadOptions();
    must(lo.payload === '35st' && !lo.passengers && !lo.cargo, 'flat load mode sends only payload');
    // Commute results panel: auto-weekends when trips=7, seasonal + summer toggle, POST /api/commute
    const [minWe7, maxWe7] = p.cmWeekendBounds('weekly', 7);
    must(minWe7 === 2 && maxWe7 === 2, '7 trips/week requires 2 weekend trips');
    const cmRes = JSON.parse(fs.readFileSync(answers[0]));
    cmRes.trip_id = 'test-trip-123';
    p.render(cmRes);
    const cmGo = walk(ids.result).find(n => n.id === 'cm-go');
    must(Boolean(cmGo), 'commute panel renders in results when trip_id is present');
    await cmGo.onclick(); await wait();
    const cmCall = bodies.at(-1);
    must(cmCall && cmCall._endpoint === '/api/commute' && cmCall.trip_id === 'test-trip-123' && cmCall.seasonal === true && cmCall.summer_price_adjust === 0, 'commute panel calls /api/commute with defaults');
    must(ids.result.text().includes('Monthly breakdown') && ids.result.text().includes('fill-up'), 'commute panel renders monthly breakdown and cadence');
    // Audit UI regressions: stateFrom load import, prevLoadUnit sync, commute focus preservation & fieldOf mapping
    const sfFlat = p.stateFrom({ payload: '250lb' });
    must(sfFlat.load_mode === 'flat' && sfFlat.load_unit === 'lb' && sfFlat.payload === '250', 'stateFrom parses flat payload with unit');
    const sfPeople = p.stateFrom({ passengers: 3, passenger_weight: '165lb', cargo: '40lb' });
    must(sfPeople.load_mode === 'people' && sfPeople.load_unit === 'lb' && sfPeople.passenger_weight === '165' && sfPeople.cargo === '40', 'stateFrom parses people/cargo weights with unit');
    ids.load_unit.value = 'st'; ids.load_unit.fire('change');
    await p.apply({ load_mode: 'people', load_unit: 'lb', passengers: '2', passenger_weight: '165', cargo: '0' });
    ids.load_unit.value = 'kg'; ids.load_unit.fire('change');
    must(Math.abs(parseFloat(ids.passenger_weight.value) - 74.8) < 1.0, 'apply() syncs prevLoadUnit so lb->kg converts cleanly');
    const tripsBefore = walk(ids.result).find(n => n.id === 'cm-trips');
    tripsBefore.value = '7'; tripsBefore.oninput({ target: tripsBefore });
    const tripsAfter = walk(ids.result).find(n => n.id === 'cm-trips');
    must(tripsBefore === tripsAfter, 'typing in #cm-trips updates in place without destroying DOM focus');
    must(walk(ids.result).find(n => n.id === 'cm-split').textContent.includes('2 weekend'), '#cm-trips oninput updates split badge in place');
    must(p.fieldOf({ field: 'commute_weekends' }) === walk(ids.result).find(n => n.id === 'cm-weekends'), 'fieldOf maps commute_weekends to #cm-weekends');
    must(p.powerOf({ mode: 'preset', preset: 'e-scooter' }) === 'EV', 'e-scooter preset maps to EV power mode');
    console.log('map ok'); return;
  }
  const stops = p.stops.map(s => s.input); stops[0].value = 'Boston, MA'; stops[1].value = 'New York, NY';
  ids.temp_on.checked = true; ids.temp_mode.value = 'weather'; ids.battery_health.value = '90'; p.prefs.charge_to = '80%'; carMode = 'manual'; ids.cons.value = '16'; ids.consUnit.value = 'kwh100km';
  while (queue.length) { await p.estimate(); console.log(ids.result.text()); console.log('-----'); }
  console.log(JSON.stringify(bodies[0]));
})().catch(e => { console.error('PAGE ERROR', e); process.exit(1); });
