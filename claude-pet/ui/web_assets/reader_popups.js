"use strict";

const popupTitles = {
  toc: '目录', bookmarks: '书签', history: '历史记录', settings: '主题与设置',
};

function updatePopupGlass(){
  tocPanel.style.setProperty('--toc-tint', `rgba(${popupBackground},${1 - popupTransparency / 100})`);
  tocPanel.style.setProperty('--toc-blur', (popupBlur * .18).toFixed(1) + 'px');
}

function setPopupColors(background, foreground){
  popupBackground = background;
  const lightText = foreground[0] * .299 + foreground[1] * .587 + foreground[2] * .114 >= 128;
  tocPanel.style.color = `rgb(${foreground})`;
  tocPanel.style.setProperty('--toc-shade', lightText ? '255,255,255' : '0,0,0');
  updatePopupGlass();
}

function popupButton(label, callback, parent, className = ''){
  const button = document.createElement('button');
  button.type = 'button';
  button.textContent = label;
  button.className = className;
  button.addEventListener('click', callback);
  parent.appendChild(button);
  return button;
}

function popupGroup(parent, className){
  const group = document.createElement('div');
  group.className = className;
  parent.appendChild(group);
  return group;
}

function popupEmpty(label){
  const message = document.createElement('p');
  message.className = 'toc-empty';
  message.textContent = label;
  tocEntries.appendChild(message);
}

function updateBookmarkRows(request, bookmarks){
  if (request !== tocRequest || popupKind !== 'bookmarks') return;
  tocEntries.textContent = '';
  selectedBookmark = null;
  const deleteButton = popupActions.querySelector('button:last-child');
  deleteButton.disabled = true;
  tocPositions = bookmarks;
  tocRows = bookmarks.map(bookmark => {
    const row = popupButton('', () => {
      selectedBookmark = bookmark.id;
      tocRows.forEach(item => item.setAttribute('aria-selected', String(item === row)));
      deleteButton.disabled = false;
    }, tocEntries);
    const title = document.createElement('span');
    title.className = 'toc-name';
    title.textContent = bookmark.label || '未命名书签';
    const page = document.createElement('span');
    page.className = 'toc-page';
    row.append(title, page);
    const jump = () => popupAction('jump', bookmark.id, true);
    row.addEventListener('dblclick', jump);
    row.addEventListener('keydown', event => {
      if (event.key === 'Enter'){
        event.preventDefault();
        jump();
      }
    });
    return row;
  });
  if (!tocRows.length) popupEmpty('还没有书签');
  updateTocPageNumbers();
}

function fillBookmarks(data){
  popupActions.hidden = false;
  const actions = popupGroup(popupActions, 'popup-row');
  popupButton('添加当前页', () => popupAction('add'), actions);
  popupButton('删除选中', () => popupAction('delete', selectedBookmark), actions);
  updateBookmarkRows(tocRequest, data);
}

const historyIcons = {
  agent: '<path d="M12 3.5l1.7 4.8 4.8 1.7-4.8 1.7L12 16.5l-1.7-4.8L5.5 10l4.8-1.7z"/><path d="M18.5 15.5l.7 1.8 1.8.7-1.8.7-.7 1.8-.7-1.8-1.8-.7 1.8-.7z"/>',
  clipboard: '<rect x="6" y="5" width="12" height="15" rx="2.2"/><path d="M9.5 5V4h5v1M9 10.5h6M9 14h4"/>',
  ocr: '<path d="M4.5 9V6.5a2 2 0 0 1 2-2H9M15 4.5h2.5a2 2 0 0 1 2 2V9M19.5 15v2.5a2 2 0 0 1-2 2H15M9 19.5H6.5a2 2 0 0 1-2-2V15M8 12h8"/>',
  ebook: '<path d="M5 5.5A1.5 1.5 0 0 1 6.5 4H19v14.5H6.5A1.5 1.5 0 0 0 5 20zM5 20a1.5 1.5 0 0 0 1.5 1H19"/>',
  search: '<circle cx="11" cy="11" r="6.5"/><path d="M16 16l4.5 4.5"/>',
};
const historySourceNames = {agent: 'Agent', clipboard: '剪贴板', ocr: 'OCR', ebook: '电子书'};

function historyIcon(name, className){
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('class', className);
  svg.setAttribute('aria-hidden', 'true');
  svg.innerHTML = historyIcons[name] || historyIcons.agent;
  return svg;
}

function historyTitle(text, keyword){
  const title = document.createElement('span');
  title.className = 'history-title';
  const at = keyword ? text.toLowerCase().indexOf(keyword.toLowerCase()) : -1;
  if (at < 0){
    title.textContent = text;
    return title;
  }
  const hit = document.createElement('mark');
  hit.textContent = text.slice(at, at + keyword.length);
  title.append(text.slice(0, at), hit, text.slice(at + keyword.length));
  return title;
}

function updateHistoryRows(request, data){
  if (request !== tocRequest || popupKind !== 'history') return;
  tocEntries.textContent = '';
  if (!data.rows.length) popupEmpty(data.keyword ? '没有找到匹配记录' : '还没有记录');
  for (const item of data.rows){
    const row = popupButton('', () => popupAction('record', item.id, true), tocEntries, 'history-row');
    row.dataset.source = item.source;
    if (item.current) row.setAttribute('aria-current', 'true');
    const text = document.createElement('span');
    text.className = 'history-text';
    const meta = document.createElement('span');
    meta.className = 'history-meta';
    meta.textContent = [historySourceNames[item.source] || 'Agent', item.time, item.charCount + ' 字'].join(' · ');
    text.append(historyTitle(item.title, data.keyword), meta);
    row.append(historyIcon(item.source, 'history-icon'), text);
    if (item.interrupted){
      const tag = document.createElement('span');
      tag.className = 'history-tag';
      tag.textContent = '未读完';
      row.appendChild(tag);
    }
    row.title = item.title;
  }
  const current = tocEntries.querySelector('[aria-current]');
  if (current) current.scrollIntoView({block:'nearest'});
}

function fillHistory(data){
  popupSearch.hidden = false;
  const field = popupGroup(popupSearch, 'history-search');
  field.appendChild(historyIcon('search', 'history-search-icon'));
  const search = document.createElement('input');
  search.type = 'search';
  search.placeholder = '搜索阅读器记录';
  search.value = data.keyword || '';
  search.setAttribute('aria-label', search.placeholder);
  field.appendChild(search);
  const sources = popupGroup(popupSearch, 'history-pills');
  let source = data.source;
  const filter = () => popupAction('filter', [source, search.value]);
  search.addEventListener('input', filter);
  for (const value of ['agent', 'clipboard', 'ocr']){
    const button = popupButton(historySourceNames[value], () => {
      source = source === value ? '' : value;
      for (const item of sources.children) item.setAttribute('aria-pressed', String(item === button && source === value));
      filter();
    }, sources);
    button.setAttribute('aria-pressed', String(value === source));
  }
  updateHistoryRows(tocRequest, data);
  return search;
}

function fillSettings(data){
  const settings = {...data.settings};
  const toolbar = popupGroup(tocEntries, 'settings-toolbar');
  const sizes = popupGroup(toolbar, 'settings-size');
  const [minSize, maxSize, sizeStep] = data.ranges.size;
  const changeSize = step => {
    settings.size = Math.max(minSize, Math.min(maxSize, settings.size + step));
    updateSize();
    popupAction('size', settings.size);
  };
  const smaller = popupButton('小', () => changeSize(-sizeStep), sizes, 'popup-control');
  smaller.setAttribute('aria-label', '缩小字号');
  const sizeLabel = document.createElement('output');
  sizeLabel.setAttribute('aria-label', '当前字号');
  sizes.appendChild(sizeLabel);
  const larger = popupButton('大', () => changeSize(sizeStep), sizes, 'popup-control');
  larger.setAttribute('aria-label', '增大字号');
  const updateSize = () => {
    sizeLabel.textContent = settings.size;
    smaller.disabled = settings.size === minSize;
    larger.disabled = settings.size === maxSize;
  };
  const columns = popupButton('', () => {
    settings.columns = settings.columns === 1 ? 2 : 1;
    updateColumns();
    popupAction('columns', settings.columns);
  }, toolbar, 'popup-control settings-pill');
  columns.setAttribute('aria-label', '双页排版');
  const updateColumns = () => {
    columns.textContent = settings.columns === 1 ? '单页' : '双页';
    columns.setAttribute('aria-pressed', String(settings.columns === 2));
  };

  const themes = popupGroup(tocEntries, 'settings-themes');
  const updateTheme = () => {
    for (const card of themes.children){
      card.setAttribute('aria-pressed', String(card.dataset.theme === settings.theme));
    }
  };
  for (const [name, label, background, foreground, weight] of data.themes){
    const button = popupButton('', () => {
      settings.theme = name;
      updateTheme();
      popupAction('theme', name);
    }, themes, 'popup-control theme-card');
    button.dataset.theme = name;
    button.style.background = background;
    button.style.color = foreground;
    button.style.fontWeight = weight;
    const sample = document.createElement('span');
    sample.className = 'settings-sample';
    sample.setAttribute('aria-hidden', 'true');
    const small = document.createElement('small');
    small.textContent = '小';
    sample.append('大', small);
    button.append(sample, label);
  }

  const custom = popupButton('自定义', () => {
    extra.hidden = !extra.hidden;
    custom.setAttribute('aria-expanded', String(!extra.hidden));
    if (!extra.hidden) custom.scrollIntoView({block: 'nearest'});
  }, tocEntries, 'popup-control settings-pill settings-custom');
  const extra = popupGroup(tocEntries, 'settings-extra');
  extra.id = 'readerCustomSettings';
  extra.hidden = true;
  custom.setAttribute('aria-expanded', 'false');
  custom.setAttribute('aria-controls', extra.id);

  const syncControls = [updateSize, updateColumns, updateTheme];
  for (const [key, label, unit] of [
    ['line_spacing', '行距', '%'], ['letter_spacing', '字距', ' px'], ['margin', '页边距', '%'],
  ]){
    const row = document.createElement('label');
    row.className = 'settings-field';
    const slider = document.createElement('input');
    slider.type = 'range';
    [slider.min, slider.max, slider.step] = data.ranges[key];
    slider.setAttribute('aria-label', label);
    const output = document.createElement('output');
    const showValue = () => { output.textContent = slider.value + unit; };
    syncControls.push(() => {
      slider.value = settings[key];
      showValue();
    });
    slider.addEventListener('input', showValue);
    slider.addEventListener('change', () => {
      settings[key] = Number(slider.value);
      popupAction('typography', [key, settings[key]]);
    });
    row.append(label, slider, output);
    extra.appendChild(row);
  }

  const fontRow = document.createElement('label');
  fontRow.className = 'settings-field';
  const font = document.createElement('select');
  font.setAttribute('aria-label', '字体');
  for (const [name, label] of data.fonts) font.add(new Option(label, name));
  font.addEventListener('change', () => {
    settings.font = font.value;
    popupAction('typography', ['font', settings.font]);
  });
  fontRow.append('字体', font);
  extra.appendChild(fontRow);
  syncControls.push(() => { font.value = settings.font; });
  popupButton('重置为默认', () => {
    Object.assign(settings, data.defaults);
    syncControls.forEach(sync => sync());
    popupAction('reset');
  }, extra, 'popup-control settings-pill');
  syncControls.forEach(sync => sync());
}

function showReaderPopup(request, kind, data, anchor, background, foreground, transparency, blur){
  if (!bridge || (kind === 'toc' && data.session !== bookSession)) return false;
  tocRequest = request;
  popupKind = kind;
  popupTransparency = transparency;
  popupBlur = blur;
  tocCurrentRow = null;
  tocRows = [];
  tocPositions = [];
  for (const node of [tocEntries, popupActions, popupSearch]) node.textContent = '';
  popupActions.hidden = true;
  popupSearch.hidden = true;
  tocTitle.textContent = popupTitles[kind];
  tocPanel.dataset.kind = kind;
  tocLayer.hidden = false;
  let focus = tocPanel;
  if (kind === 'toc') fillToc(data.entries);
  else if (kind === 'bookmarks') fillBookmarks(data);
  else if (kind === 'history') focus = fillHistory(data);
  else if (kind === 'settings') fillSettings(data);
  setPopupColors(background, foreground);
  const [x, width, align] = anchor;
  const panelWidth = tocPanel.offsetWidth;
  const left = align === 'right' ? x + width - panelWidth
    : align === 'center' ? x + (width - panelWidth) / 2 : x;
  tocPanel.style.left = Math.max(12, Math.min(left, window.innerWidth - panelWidth - 12)) + 'px';
  updateTocPageNumbers();
  updateTocChapter(data.chapter);
  focus.focus({preventScroll:true});
  if (tocCurrentRow) tocCurrentRow.scrollIntoView({block:'nearest'});
  return true;
}
