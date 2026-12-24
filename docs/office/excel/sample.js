/* One bank's public record: a small drawing in the pane, and a finished sheet in the workbook.
   The drawing comes with the pane, so opening the pane asks for nothing more. The finished sheet is fetched from
   liquilens.in only when its button is chosen. Nothing from the workbook is read or sent. */
(function (root, factory) {
  if (typeof module === 'object' && module.exports) module.exports = factory();
  else root.OfficeSample = factory();
}(typeof globalThis !== 'undefined' ? globalThis : this, function () {
  'use strict';
  var BOOK = 'https://liquilens.in/sample/liquilens-sample.xlsx', LIMIT = 2 * 1024 * 1024;
  async function download(fetcher) {
    var controller = new AbortController(), timer = setTimeout(function () { controller.abort(); }, 30000);
    try {
      var response = await fetcher(BOOK, {credentials: 'omit', referrerPolicy: 'no-referrer', cache: 'no-cache', signal: controller.signal});
      return response.ok ? new Uint8Array(await response.arrayBuffer()) : null;
    } catch (error) { return null; } finally { clearTimeout(timer); }
  }
  async function book(fetcher) {
    var bytes = await download(fetcher);
    if (!bytes) throw new Error('The sample could not be downloaded. Check the connection, then try again.');
    // A workbook is a zip file. An error page or a cut download never reaches Excel.
    if (bytes.length > LIMIT || bytes.length < 1000 || bytes[0] !== 0x50 || bytes[1] !== 0x4B) throw new Error('The sample did not arrive whole, so nothing was added.');
    for (var text = '', i = 0; i < bytes.length; i += 32768) text += String.fromCharCode.apply(null, bytes.subarray(i, i + 32768));
    return btoa(text);
  }
  async function insert(Excel, fetcher) {
    var data = await book(fetcher);
    return Excel.run(async function (context) {
      var added = context.workbook.insertWorksheetsFromBase64(data, {positionType: 'End'});
      await context.sync();
      var first = context.workbook.worksheets.getItem(added.value[0]);
      first.activate();
      first.load('name');
      await context.sync();
      return {count: added.value.length, name: first.name};
    });
  }
  function record(value) {
    var years = value && value.years, wide = Array.isArray(years) ? years.length : 0;
    var fits = function (list, test) { return Array.isArray(list) && list.length === wide && list.every(test); };
    var text = function (v) { return typeof v === 'string' && v.length < 200; };
    var colours = {};
    if (!value || value.schema !== 'liquilens.instrument.v1' || wide < 2 || wide > 60 || !years.every(text) || !Array.isArray(value.layers) ||
        !fits(value.says, function (s) { return Array.isArray(s) && s.length === 2 && s.every(text); }) || !Array.isArray(value.lines) || !value.lines.length || value.lines.length > 20 ||
        !Array.isArray(value.drought) || !Number.isInteger(value.opens_at) || value.opens_at < 0 || value.opens_at >= wide) return null;
    value.layers.forEach(function (layer) { if (/^#[0-9a-f]{6}$/i.test(layer.colour)) colours[layer.id] = layer.colour; });
    var whole = value.lines.every(function (line) {
      return text(line.name) && colours[line.layer] && fits(line.says, text) && fits(line.steps, function (s) { return s === null || (Number.isInteger(s) && s > 0 && s < 9); });
    });
    return whole ? {years: years, says: value.says, lines: value.lines, drought: value.drought, opens: value.opens_at, colours: colours} : null;
  }
  function draw(field, value) {
    var d = record(value);
    if (!d) return null;
    var node = function (tag, name, text) { var n = document.createElement(tag); if (name) n.className = name; if (text) n.textContent = text; return n; };
    var year = node('strong'), says = node('p', 'sample-says'), word = node('p', 'sample-word'), strips = node('div', 'sample-strips'), at = -1, row = 0;
    var cells = d.lines.map(function (line) {
      var strip = node('div', 'sample-strip'), bars = node('div', 'sample-bars');
      bars.style.gridTemplateColumns = 'repeat(' + d.years.length + ',1fr)';
      var list = line.steps.map(function (step, i) {
        var cell = node('s', d.drought.indexOf(i) >= 0 ? 'dry' : ''), bar = node('u');
        bar.style.height = step === null ? '0' : step * 12.5 + '%';
        bar.style.background = d.colours[line.layer];
        cell.append(bar); bars.append(cell);
        return cell;
      });
      strip.append(node('b', '', line.name), bars); strips.append(strip);
      return list;
    });
    function go(to, line) {
      to = Math.max(0, Math.min(d.years.length - 1, to));
      if (line !== undefined) row = line;
      if (to !== at) cells.forEach(function (list) { if (at >= 0) list[at].classList.remove('at'); list[to].classList.add('at'); });
      at = to;
      year.textContent = d.years[at]; says.textContent = d.says[at][0];
      word.textContent = d.lines[row].name + ': ' + d.lines[row].says[at];
      strips.setAttribute('aria-valuenow', at + 1);
      strips.setAttribute('aria-valuetext', d.years[at] + ': ' + d.says[at][0]);
    }
    function under(event) {
      var box = strips.querySelector('.sample-bars').getBoundingClientRect(), all = strips.getBoundingClientRect();
      go(Math.floor((event.clientX - box.left) / box.width * d.years.length), Math.max(0, Math.min(d.lines.length - 1, Math.floor((event.clientY - all.top) / all.height * d.lines.length))));
    }
    strips.tabIndex = 0;
    strips.setAttribute('role', 'slider'); strips.setAttribute('aria-label', 'Year'); strips.setAttribute('aria-valuemin', 1); strips.setAttribute('aria-valuemax', d.years.length);
    strips.addEventListener('pointermove', under);
    strips.addEventListener('pointerdown', under);
    strips.addEventListener('keydown', function (event) {
      var to = {ArrowLeft: at - 1, ArrowRight: at + 1, Home: 0, End: d.years.length - 1}[event.key];
      if (to !== undefined) { event.preventDefault(); go(to); }
    });
    go(d.opens, Math.max(0, d.lines.findIndex(function (line) { return line.id === 'rain'; })));
    field.replaceChildren(year, says, strips, word);
    field.hidden = false;
    return go;
  }
  return {book: book, insert: insert, record: record, draw: draw};
}));
