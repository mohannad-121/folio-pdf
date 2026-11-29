/**
 * A minimal Acrobat JavaScript object model for the sandbox.
 *
 * `PRELUDE` runs once inside each QuickJS context. It defines the document (`this` is the global
 * object, as in Acrobat), `this.getField(name)` Field objects (value, valueAsString, display,
 * readonly, required...), `event`, `app` (alert / response / launchURL through host dialogs),
 * `console.println`, `util.printf / printd / scand / printx`, `color`, `display` and the AF*
 * format, keystroke, calculate and validate functions. Everything reaches the outside world
 * only through the `__host` functions the worker installs; there is no network, no DOM and no
 * timers.
 *
 * The AF* helpers and util.printf / printd are implemented host-side with viewer/afFormat.ts so
 * the sandbox formats exactly like the native (script-free) form filling.
 */
import { acceptsKeystroke, commitValue, formatFromAfCall, formattedText, formatHint, printd, printf, scand, simpleCalculate } from '../afFormat'

// The prelude is plain ES2020 run inside QuickJS. Keep it free of template literals.
export const PRELUDE = String.raw`
(function (G) {
  'use strict';
  var H = G.__host;
  delete G.__host;
  var S = { fields: {}, doc: { numPages: 1, pageNum: 0, fileName: '', info: {} }, changes: { values: {}, props: {} }, effects: [], event: null };
  var hasOwn = function (o, k) { return Object.prototype.hasOwnProperty.call(o, k); };
  var NUM = /^\s*[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?\s*$/;
  function NotAllowedError(msg) { var e = new Error(msg || 'This operation is not allowed in the browser sandbox.'); e.name = 'NotAllowedError'; return e; }
  function st(name) {
    if (!hasOwn(S.fields, name)) { var e = new Error('Field ' + name + ' does not exist.'); e.name = 'InvalidGetError'; throw e; }
    return S.fields[name];
  }
  function patchProp(name, k, v) { var p = S.changes.props[name] || (S.changes.props[name] = {}); p[k] = v; }
  function setValue(name, v) {
    var f = st(name), out;
    if (f.type === 'checkbox') out = v === true || (v !== false && v != null && String(v) !== 'Off' && String(v) !== '' && String(v) !== 'false');
    else if (f.type === 'radio') out = v == null || v === false || String(v) === 'Off' ? '' : String(v);
    else if (Array.isArray(v)) out = v.map(String);
    else out = v == null ? '' : String(v);
    f.value = out;
    S.changes.values[name] = out;
  }
  function isColor(c) { return Array.isArray(c) && typeof c[0] === 'string' && ['T', 'G', 'RGB', 'CMYK'].indexOf(c[0]) >= 0; }

  function Field(name) { Object.defineProperty(this, 'name', { value: name, enumerable: true }); }
  var FP = Field.prototype;
  function prop(k, get, set) { Object.defineProperty(FP, k, { get: get, set: set || function () {}, enumerable: true }); }
  prop('value', function () {
    var f = st(this.name), v = f.value;
    if (f.type === 'checkbox') return v === true ? (f.exportValue || 'Yes') : 'Off';
    if (f.type === 'radio') return v ? v : 'Off';
    if (Array.isArray(v)) return v.length === 1 ? v[0] : v.slice();
    if (f.type === 'text' && typeof v === 'string' && NUM.test(v)) return Number(v);
    return v == null ? '' : v;
  }, function (v) { setValue(this.name, v); });
  prop('valueAsString', function () { var v = this.value; return Array.isArray(v) ? v.join(',') : String(v); });
  prop('rawValue', function () { return st(this.name).value; });
  prop('type', function () { var t = st(this.name).type; return t === 'radio' ? 'radiobutton' : t === 'other' ? 'text' : t; });
  prop('readonly', function () { return !!st(this.name).readonly; }, function (v) { st(this.name).readonly = !!v; patchProp(this.name, 'readonly', !!v); });
  prop('required', function () { return !!st(this.name).required; }, function (v) { st(this.name).required = !!v; patchProp(this.name, 'required', !!v); });
  prop('display', function () { return st(this.name).display | 0; }, function (v) {
    v = Number(v) | 0; if (v < 0 || v > 3) return; st(this.name).display = v; patchProp(this.name, 'display', v);
  });
  prop('hidden', function () { return st(this.name).display === 1; }, function (v) { this.display = v ? 1 : 0; });
  ['textColor', 'fillColor', 'borderColor', 'strokeColor', 'bgColor', 'fgColor'].forEach(function (k) {
    var key = k === 'strokeColor' ? 'borderColor' : k === 'bgColor' ? 'fillColor' : k === 'fgColor' ? 'textColor' : k;
    prop(k, function () { var c = st(this.name)[key]; return c ? c.slice() : ['T']; }, function (c) {
      if (!isColor(c)) return; st(this.name)[key] = c.slice(); patchProp(this.name, key, c.slice());
    });
  });
  prop('userName', function () { return st(this.name).tooltip || ''; }, function (v) { st(this.name).tooltip = String(v); patchProp(this.name, 'tooltip', String(v)); });
  prop('page', function () { return st(this.name).page - 1; });
  prop('rect', function () { return st(this.name).rect.slice(); });
  prop('defaultValue', function () { return st(this.name).defaultValue || ''; });
  prop('exportValues', function () { var e = st(this.name).exportValue; return e ? [e] : []; });
  prop('numItems', function () { return (st(this.name).options || []).length; });
  prop('multiline', function () { return !!st(this.name).multiline; });
  prop('charLimit', function () { return st(this.name).maxLen || 0; });
  prop('editable', function () { return st(this.name).type === 'combobox'; });
  prop('doc', function () { return G; });
  prop('currentValueIndices', function () {
    var f = st(this.name), o = f.options || [];
    for (var i = 0; i < o.length; i++) if (o[i].value === f.value || o[i].label === f.value) return i;
    return -1;
  }, function (i) { var o = st(this.name).options || []; if (o[i | 0]) setValue(this.name, o[i | 0].value); });
  FP.getItemAt = function (i, bExport) { var o = st(this.name).options || []; var it = o[i | 0]; if (!it) return null; return bExport === false ? it.label : it.value; };
  FP.isBoxChecked = function () { var f = st(this.name); return f.type === 'checkbox' ? f.value === true : !!f.value; };
  FP.isDefaultChecked = function () { return false; };
  FP.checkThisBox = function (i, b) {
    var f = st(this.name), on = b === undefined ? true : !!b;
    if (f.type === 'checkbox') setValue(this.name, on);
    else if (f.type === 'radio') setValue(this.name, on ? (f.exportValue || 'Yes') : '');
  };
  FP.setFocus = function () { S.effects.push({ type: 'focus', field: this.name }); };
  FP.getArray = function () {
    var p = this.name + '.', out = [];
    for (var k in S.fields) if (k.indexOf(p) === 0) out.push(new Field(k));
    return out.length ? out : [this];
  };
  FP.buttonSetCaption = function (c) { st(this.name).caption = String(c); patchProp(this.name, 'caption', String(c)); };
  FP.buttonGetCaption = function () { return st(this.name).caption || ''; };
  FP.setItems = function (items) {
    if (!Array.isArray(items)) return;
    var opts = items.map(function (it) { return Array.isArray(it) ? { label: String(it[0]), value: String(it.length > 1 ? it[1] : it[0]) } : { label: String(it), value: String(it) }; });
    st(this.name).options = opts; patchProp(this.name, 'options', opts);
  };
  FP.clearItems = function () { st(this.name).options = []; patchProp(this.name, 'options', []); };
  FP.insertItemAt = function (label, exp, idx) {
    var o = (st(this.name).options || []).slice(); var it = { label: String(label), value: String(exp == null ? label : exp) };
    o.splice(idx == null || idx < 0 ? o.length : idx | 0, 0, it); st(this.name).options = o; patchProp(this.name, 'options', o);
  };
  FP.deleteItemAt = function (idx) { var o = (st(this.name).options || []).slice(); o.splice(idx == null ? -1 : idx | 0, 1); st(this.name).options = o; patchProp(this.name, 'options', o); };
  FP.toString = function () { return '[object Field]'; };

  // ---- the document (this) -------------------------------------------------------------------
  G.getField = function (name) {
    name = String(name);
    if (hasOwn(S.fields, name)) return new Field(name);
    var p = name + '.';
    for (var k in S.fields) if (k.indexOf(p) === 0) return new Field(name);
    return null;
  };
  G.getNthFieldName = function (i) { return Object.keys(S.fields)[i | 0] || null; };
  Object.defineProperty(G, 'numFields', { get: function () { return Object.keys(S.fields).length; }, enumerable: true });
  Object.defineProperty(G, 'numPages', { get: function () { return S.doc.numPages; }, enumerable: true });
  Object.defineProperty(G, 'pageNum', {
    get: function () { return S.doc.pageNum; },
    set: function (v) { v = Number(v) | 0; if (v >= 0 && v < S.doc.numPages) { S.doc.pageNum = v; S.effects.push({ type: 'goto', page: v + 1 }); } },
    enumerable: true,
  });
  Object.defineProperty(G, 'documentFileName', { get: function () { return S.doc.fileName; }, enumerable: true });
  Object.defineProperty(G, 'path', { get: function () { return '/' + S.doc.fileName; }, enumerable: true });
  Object.defineProperty(G, 'info', { get: function () { return S.doc.info; }, enumerable: true });
  Object.defineProperty(G, 'title', { get: function () { return S.doc.info.Title || ''; }, enumerable: true });
  Object.defineProperty(G, 'author', { get: function () { return S.doc.info.Author || ''; }, enumerable: true });
  G.dirty = false;
  G.calculate = true;
  G.resetForm = function (a) {
    var names = a == null ? null : Array.isArray(a) ? a.map(String) : [String(a)];
    for (var k in S.fields) {
      var f = S.fields[k];
      if (f.readonly || ['text', 'checkbox', 'radio', 'combobox', 'listbox'].indexOf(f.type) < 0) continue;
      if (names && !names.some(function (n) { return k === n || k.indexOf(n + '.') === 0; })) continue;
      setValue(k, f.type === 'checkbox' ? false : f.defaultValue || '');
    }
  };
  G.submitForm = function (o) {
    var opts = typeof o === 'string' ? { cURL: o, bFDF: arguments[1] !== false } : o || {};
    var as = String(opts.cSubmitAs || (opts.bFDF === false ? 'HTML' : 'FDF')).toLowerCase();
    if (['fdf', 'xfdf', 'html', 'pdf'].indexOf(as) < 0) as = 'fdf';
    S.effects.push({ type: 'submit', url: String(opts.cURL || ''), format: as, fields: Array.isArray(opts.aFields) ? opts.aFields.map(String) : null });
  };
  G.calculateNow = function () { S.effects.push({ type: 'calculate' }); };
  G.print = function () { S.effects.push({ type: 'print' }); };
  G.gotoNamedDest = function () { console.println('gotoNamedDest is not supported in the browser.'); };
  G.mailDoc = G.mailForm = G.saveAs = G.importDataObject = G.exportDataObject = G.importIcon = G.submitToServer = function () { throw NotAllowedError(); };
  G.getPageNthWord = function () { return ''; };
  G.getPageNumWords = function () { return 0; };
  G.closeDoc = function () { throw NotAllowedError(); };

  // ---- app --------------------------------------------------------------------------------------
  var app = {
    viewerType: 'Reader', viewerVariation: 'Reader', viewerVersion: 21.0, formsVersion: 21.0, platform: 'UNIX', language: 'ENU',
    calculate: true, runtimeHighlight: false, focusRect: true, fs: { isFullScreen: false }, activeDocs: [G],
    alert: function (c, nIcon, nType, cTitle) {
      var o = c && typeof c === 'object' ? c : { cMsg: c, nIcon: nIcon, nType: nType, cTitle: cTitle };
      return H.alert(JSON.stringify({ msg: String(o.cMsg == null ? '' : o.cMsg), icon: o.nIcon | 0, type: o.nType | 0, title: o.cTitle == null ? '' : String(o.cTitle) }));
    },
    response: function (q, cTitle, cDefault, bPassword, cLabel) {
      var o = q && typeof q === 'object' ? q : { cQuestion: q, cTitle: cTitle, cDefault: cDefault, bPassword: bPassword, cLabel: cLabel };
      var r = H.response(JSON.stringify({ question: String(o.cQuestion == null ? '' : o.cQuestion), title: o.cTitle == null ? '' : String(o.cTitle), default: o.cDefault == null ? '' : String(o.cDefault), password: !!o.bPassword, label: o.cLabel == null ? '' : String(o.cLabel) }));
      return r === null || r === undefined ? null : String(r);
    },
    launchURL: function (url) { H.launch(String(url)); },
    beep: function () {},
    setTimeOut: function () { console.println('app.setTimeOut is not supported in the browser sandbox.'); return { id: 0 }; },
    setInterval: function () { console.println('app.setInterval is not supported in the browser sandbox.'); return { id: 0 }; },
    clearTimeOut: function () {}, clearInterval: function () {},
    goBack: function () {}, goForward: function () {},
    execMenuItem: function (m) { if (String(m) === 'Print') S.effects.push({ type: 'print' }); },
    popUpMenu: function () { return null; }, popUpMenuEx: function () { return null; },
    mailMsg: function () { throw NotAllowedError(); },
    newDoc: function () { throw NotAllowedError(); }, openDoc: function () { throw NotAllowedError(); },
    trustedFunction: function (f) { return f; }, beginPriv: function () {}, endPriv: function () {},
    thermometer: { begin: function () {}, end: function () {}, value: 0, duration: 0, text: '', cancelled: false },
  };
  G.app = app;

  // ---- console, util, color, constants ---------------------------------------------------------
  var con = {
    println: function (s) { H.print(String(s)); },
    show: function () { H.consoleCtl('show'); }, hide: function () { H.consoleCtl('hide'); }, clear: function () { H.consoleCtl('clear'); },
  };
  con.log = con.println;
  G.console = con;
  G.util = {
    printf: function (fmt) { return H.printf(JSON.stringify({ fmt: String(fmt), args: Array.prototype.slice.call(arguments, 1).map(function (a) { return a instanceof Date ? a.getTime() : a; }) })); },
    printd: function (fmt, d) { var ms = d instanceof Date ? d.getTime() : Number(d); return H.printd(JSON.stringify({ fmt: fmt, ms: ms })); },
    scand: function (fmt, s) { var ms = H.scand(JSON.stringify({ fmt: fmt, text: String(s) })); return ms < 0 ? null : new Date(ms); },
    printx: function (fmt, s) {
      var out = '', src = String(s), j = 0, f = String(fmt);
      for (var i = 0; i < f.length && j <= src.length; i++) {
        var c = f[i];
        if (c === '?') { if (j < src.length) out += src[j++]; }
        else if (c === 'X') { while (j < src.length && !/[A-Za-z0-9]/.test(src[j])) j++; if (j < src.length) out += src[j++]; }
        else if (c === 'A') { while (j < src.length && !/[A-Za-z]/.test(src[j])) j++; if (j < src.length) out += src[j++]; }
        else if (c === '9') { while (j < src.length && !/[0-9]/.test(src[j])) j++; if (j < src.length) out += src[j++]; }
        else if (c === '*') { out += src.slice(j); j = src.length; }
        else if (c === '\\') { i++; if (i < f.length) out += f[i]; }
        else out += c;
      }
      return out;
    },
  };
  G.color = {
    transparent: ['T'], black: ['G', 0], white: ['G', 1], red: ['RGB', 1, 0, 0], green: ['RGB', 0, 1, 0], blue: ['RGB', 0, 0, 1],
    cyan: ['CMYK', 1, 0, 0, 0], magenta: ['CMYK', 0, 1, 0, 0], yellow: ['CMYK', 0, 0, 1, 0], dkGray: ['G', 0.25], gray: ['G', 0.5], ltGray: ['G', 0.75],
    equal: function (a, b) { return JSON.stringify(a) === JSON.stringify(b); },
    convert: function (c) { return c; },
  };
  G.display = { visible: 0, hidden: 1, noPrint: 2, noView: 3 };
  G.border = { s: 'solid', b: 'beveled', d: 'dashed', i: 'inset', u: 'underline' };
  G.style = { ch: 'check', cr: 'cross', di: 'diamond', ci: 'circle', st: 'star', sq: 'square' };
  G.position = { textOnly: 0, iconOnly: 1, iconTextV: 2, textIconV: 3, iconTextH: 4, textIconH: 5, overlay: 6 };
  G.scaleHow = { proportional: 0, anamorphic: 1 };
  G.scaleWhen = { always: 0, never: 1, tooBig: 2, tooSmall: 3 };
  G.highlight = { n: 'none', i: 'invert', p: 'push', o: 'outline' };
  G.zoomtype = { none: 'NoVary', fitP: 'FitPage', fitW: 'FitWidth', fitH: 'FitHeight', fitV: 'FitVisibleWidth' };
  G.font = { Times: 'Times-Roman', TimesB: 'Times-Bold', Helv: 'Helvetica', HelvB: 'Helvetica-Bold', Cour: 'Courier', CourB: 'Courier-Bold', Symbol: 'Symbol', ZapfD: 'ZapfDingbats' };

  // ---- AF* functions (forms) -------------------------------------------------------------------
  function afCall(fn, args) {
    var e = S.event; if (!e) return;
    var r = JSON.parse(H.af(fn, JSON.stringify(Array.prototype.slice.call(args)), JSON.stringify({
      name: e.name, value: e.value == null ? '' : String(e.value), change: e.change == null ? '' : String(e.change),
      willCommit: !!e.willCommit, selStart: e.selStart | 0, selEnd: e.selEnd | 0,
    })));
    if (hasOwn(r, 'value')) e.value = r.value;
    if (hasOwn(r, 'change')) e.change = r.change;
    if (hasOwn(r, 'rc')) e.rc = r.rc;
    if (r.alert) app.alert(r.alert, 1);
  }
  ['AFNumber_Format', 'AFNumber_Keystroke', 'AFPercent_Format', 'AFPercent_Keystroke', 'AFDate_Format', 'AFDate_FormatEx',
    'AFDate_Keystroke', 'AFDate_KeystrokeEx', 'AFTime_Format', 'AFTime_FormatEx', 'AFTime_Keystroke', 'AFTime_KeystrokeEx',
    'AFSpecial_Format', 'AFSpecial_Keystroke', 'AFSpecial_KeystrokeEx'].forEach(function (n) { G[n] = function () { afCall(n, arguments); }; });
  G.AFSimple_Calculate = function (op, fields) {
    var names = typeof fields === 'string' ? fields.split(',') : Array.isArray(fields) ? fields : [];
    var vals = [];
    names.forEach(function (n) {
      var f = G.getField(String(n).trim()); if (!f) return;
      f.getArray().forEach(function (k) { if (hasOwn(S.fields, k.name)) vals.push(S.fields[k.name].value); });
    });
    S.event.value = H.simple(String(op), JSON.stringify(vals));
  };
  G.AFRange_Validate = function (bGreater, nGreater, bLess, nLess) {
    var e = S.event; if (!e || e.value === '' || e.value == null) return;
    var v = Number(String(e.value).replace(/,/g, '')), msg = '';
    if (bGreater && bLess) { if (v < nGreater || v > nLess) msg = 'The value entered must be greater than or equal to ' + nGreater + ' and less than or equal to ' + nLess + '.'; }
    else if (bGreater) { if (v < nGreater) msg = 'The value entered must be greater than or equal to ' + nGreater + '.'; }
    else if (bLess) { if (v > nLess) msg = 'The value entered must be less than or equal to ' + nLess + '.'; }
    if (msg) { app.alert(msg, 1); e.rc = false; }
  };
  G.AFMakeNumber = function (s) {
    if (typeof s === 'number') return s;
    if (s == null) return null;
    var t = String(s).trim().replace(/,/g, '.').replace(/[^0-9.+-]/g, '');
    var n = parseFloat(t); return isNaN(n) ? null : n;
  };
  G.AFMergeChange = function (e) {
    if (e.willCommit) return e.value;
    var v = String(e.value); return v.substring(0, e.selStart) + e.change + v.substring(e.selEnd);
  };
  G.AFParseDateEx = function (s, fmt) { var ms = H.scand(JSON.stringify({ fmt: String(fmt), text: String(s) })); return ms < 0 ? null : new Date(ms); };
  G.AFExtractNums = function (s) { var m = String(s).match(/\d+/g); return m ? m : null; };

  // ---- inspection and debugging ---------------------------------------------------------------
  function show(v, depth) {
    try {
      if (v === null) return 'null';
      if (v === undefined) return 'undefined';
      var t = typeof v;
      if (t === 'string') return depth === 0 ? v : JSON.stringify(v.length > 300 ? v.slice(0, 300) + '...' : v);
      if (t === 'number' || t === 'boolean' || t === 'bigint') return String(v);
      if (t === 'function') return 'function ' + (v.name || '') + '()';
      if (v instanceof Field) return '[object Field ' + v.name + ']';
      if (v instanceof Date) return v.toString();
      if (v instanceof Error) return v.name + ': ' + v.message;
      if (v === G) return '[object Doc]';
      if ((depth | 0) > 2) return Array.isArray(v) ? '[...]' : '{...}';
      if (Array.isArray(v)) return '[' + v.slice(0, 20).map(function (x) { return show(x, (depth | 0) + 1); }).join(', ') + (v.length > 20 ? ', ...' : '') + ']';
      var keys = Object.keys(v).slice(0, 20);
      return '{' + keys.map(function (k) { return k + ': ' + show(v[k], (depth | 0) + 1); }).join(', ') + (Object.keys(v).length > 20 ? ', ...' : '') + '}';
    } catch (e) { return '[unprintable]'; }
  }
  var BASE = null;
  var dbg = { on: false, bps: {}, watches: [], step: 0, stepDepth: 0 };
  function depth() { try { return String(new Error().stack || '').split('\n').length; } catch (e) { return 0; } }
  function snapshot(key, line, d) {
    var ev = {}, e = S.event || {};
    ['name', 'type', 'targetName', 'value', 'change', 'willCommit', 'rc', 'selStart', 'selEnd'].forEach(function (k) { ev[k] = show(e[k], 1); });
    var globals = {}, n = 0;
    Object.getOwnPropertyNames(G).forEach(function (k) {
      if (n >= 60 || (BASE && hasOwn(BASE, k)) || k.indexOf('__') === 0) return;
      var d2 = Object.getOwnPropertyDescriptor(G, k); if (!d2 || !('value' in d2)) return;
      globals[k] = show(d2.value, 1); n++;
    });
    var watches = dbg.watches.map(function (w) { var r; try { r = show((0, eval)(w), 1); } catch (err) { r = String(err && err.message || err); } return { expr: w, value: r }; });
    return { key: key, line: line, depth: d, event: ev, globals: globals, watches: watches };
  }
  G.__dbg = function (key, line) {
    if (!dbg.on) return;
    var bp = dbg.bps[key], hit = !!(bp && bp.indexOf(line) >= 0), d = 0;
    if (!hit) {
      if (dbg.step === 0) return;
      if (dbg.step === 2) { d = depth(); if (d > dbg.stepDepth) return; }
    }
    if (!d) d = depth();
    var cmd = H.pause(JSON.stringify(snapshot(key, line, d)));
    if (cmd === 'step') dbg.step = 1;
    else if (cmd === 'over') { dbg.step = 2; dbg.stepDepth = d; }
    else if (cmd === 'stop') { dbg.on = false; throw new Error('__folio_stop__'); }
    else dbg.step = 0;
  };
  G.__compiles = function (src) { try { new Function(src); return true; } catch (e) { return false; } };
  G.__inspect = function (v) { return show(v, 0); };
  G.__begin = function (json) {
    var o = JSON.parse(json), e = o.event || {};
    S.fields = o.fields || {};
    S.doc = o.doc || S.doc;
    S.changes = { values: {}, props: {} };
    S.effects = [];
    var target = e.target ? (hasOwn(S.fields, e.target) ? new Field(e.target) : null) : G;
    var ev = {
      name: e.name, type: e.type, value: e.value === undefined ? '' : e.value, change: e.change || '', changeEx: '', willCommit: !!e.willCommit,
      rc: true, selStart: e.selStart | 0, selEnd: e.selEnd | 0, keyDown: false, modifier: !!e.modifier, shift: !!e.shift,
      commitKey: e.commitKey | 0, fieldFull: false, targetName: e.target || '', source: target, target: target,
    };
    S.event = ev;
    G.event = ev;
    var dc = o.debug;
    dbg.on = !!dc; dbg.bps = (dc && dc.breakpoints) || {}; dbg.watches = (dc && dc.watches) || []; dbg.step = dc && dc.breakOnStart ? 1 : 0; dbg.stepDepth = 0;
  };
  G.__finish = function () {
    var e = S.event || {}, v = e.value;
    if (v === null || v === undefined) v = '';
    else if (typeof v === 'number') v = isFinite(v) ? String(v) : '';
    else if (typeof v === 'boolean') v = v ? 'true' : 'false';
    else if (typeof v !== 'string') v = String(v);
    dbg.on = false;
    return JSON.stringify({ rc: e.rc !== false, value: v, change: e.change == null ? '' : String(e.change), selStart: e.selStart, selEnd: e.selEnd, changes: S.changes, effects: S.effects });
  };
  G.__seal = function () {
    BASE = {};
    Object.getOwnPropertyNames(G).forEach(function (k) { BASE[k] = true; });
    BASE.event = true;
  };
})(globalThis);
__seal();
`

// ---- host side of the AF* functions ------------------------------------------------------------

interface AfEvent {
  name: string
  value: string
  change: string
  willCommit: boolean
  selStart: number
  selEnd: number
}

/** AF* format / keystroke behaviour for one event, using the same rules as native form filling. */
export function hostAf(fn: string, args: unknown[], ev: AfEvent): { value?: string; change?: string; rc?: boolean; alert?: string } {
  const fmt = formatFromAfCall(fn, args)
  if (!fmt) return {}
  if (fn.includes('_Format')) return { value: formattedText(fmt, ev.value) }
  // Keystroke
  if (!ev.willCommit) {
    const v = ev.value
    const next = v.slice(0, ev.selStart) + ev.change + v.slice(Math.max(ev.selStart, ev.selEnd))
    return acceptsKeystroke(fmt, next) ? {} : { rc: false }
  }
  const r = commitValue(fmt, ev.value)
  if (r.ok) return fmt.kind === 'date' || fmt.kind === 'time' || fmt.kind === 'mask' || fmt.kind === 'zip' || fmt.kind === 'zip4' || fmt.kind === 'phone' || fmt.kind === 'ssn' ? { value: r.value } : {}
  const hint = formatHint(fmt)
  return { rc: false, alert: `The value entered does not match the format of the field${hint ? ` [ ${hint} ]` : ''}` }
}

const SIMPLE_OPS: Record<string, string> = { SUM: 'sum', PRD: 'product', AVG: 'average', MIN: 'min', MAX: 'max' }

export function hostSimple(op: string, values: unknown[]): string {
  const vals = values.map((v) => (typeof v === 'boolean' ? v : Array.isArray(v) ? String(v[0] ?? '') : v == null ? '' : String(v)))
  return simpleCalculate(SIMPLE_OPS[op.toUpperCase()] ?? 'sum', vals)
}

export function hostPrintf(fmt: string, args: unknown[]): string {
  return printf(fmt, args)
}

export function hostPrintd(fmt: unknown, ms: number): string {
  return printd(typeof fmt === 'number' ? fmt : String(fmt ?? ''), ms)
}

export function hostScand(fmt: unknown, text: string): number {
  return scand(typeof fmt === 'number' ? fmt : String(fmt ?? ''), text) ?? -1
}
