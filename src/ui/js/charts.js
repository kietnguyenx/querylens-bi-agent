// src/ui/js/charts.js — Plotly.js 5-Mode Interactive Chart Engine & Sparkline SVG

const PALETTE = ['#c84b31', '#1e6b52', '#b46d12', '#2f4858', '#6c7582', '#9e3b26', '#2a8c6c'];

export function renderSparkline(svgEl, points, isPositive = true) {
  if (!svgEl) return;
  if (!points || points.length < 2) {
    svgEl.innerHTML =
      '<text x="8" y="42" font-size="11" fill="#6c7582">Đang chờ dữ liệu xu hướng...</text>';
    return;
  }

  const values = points.map((p) => Number(p.value) || 0);
  const min = Math.min(...values);
  const max = Math.max(...values);
  const span = max - min || 1;

  const left = 10;
  const right = 328;
  const top = 12;
  const bottom = 54;
  const stepX = (right - left) / (points.length - 1);

  const coords = points.map((p, idx) => {
    const x = left + idx * stepX;
    const y = bottom - ((Number(p.value) - min) / span) * (bottom - top);
    return { x: Number(x.toFixed(1)), y: Number(y.toFixed(1)), label: p.label };
  });

  const d = coords.map((c, i) => `${i === 0 ? 'M' : 'L'}${c.x},${c.y}`).join(' ');
  const stroke = isPositive ? '#1e6b52' : '#c84b31';
  const last = coords[coords.length - 1];
  const mid = coords[Math.floor(coords.length / 2)];
  const first = coords[0];

  const shortLbl = (s) => (s && s.length > 7 ? s.slice(2, 7) : s || '');

  svgEl.innerHTML = `
    <path d="${d}" fill="none" stroke="${stroke}" stroke-width="2.6"
          stroke-linecap="round" stroke-linejoin="round" class="spark-line" />
    <circle cx="${last.x}" cy="${last.y}" r="4.5" fill="${stroke}" />
    <text x="${first.x}" y="70" font-size="10" fill="#6c7582">${shortLbl(first.label)}</text>
    <text x="${mid.x}" y="70" text-anchor="middle" font-size="10" fill="#6c7582">${shortLbl(mid.label)}</text>
    <text x="${last.x}" y="70" text-anchor="end" font-size="10" font-weight="700" fill="#14171a">${shortLbl(last.label)}</text>
  `;
}

function detectColumns(rows, chartConfig = {}) {
  const keys = Object.keys(rows[0] || {});
  const numericCols = keys.filter((k) =>
    rows.some((r) => typeof r[k] === 'number' && !Number.isNaN(r[k]))
  );
  const textCols = keys.filter((k) => !numericCols.includes(k));

  const xCol = chartConfig?.x && keys.includes(chartConfig.x) ? chartConfig.x : textCols[0] || keys[0];
  const yCol =
    chartConfig?.y && keys.includes(chartConfig.y)
      ? chartConfig.y
      : numericCols.find((c) => c !== xCol) || numericCols[0] || keys[1] || keys[0];
  const y2Col = numericCols.find((c) => c !== yCol && c !== xCol) || null;

  return { keys, xCol, yCol, y2Col, numericCols };
}

export function suggestChartMode(rows, chartConfig = {}) {
  if (!rows || rows.length === 0) return 'table';
  const hint = (chartConfig?.type || '').toLowerCase();
  if (hint === 'line') return 'line';
  if (hint === 'pie' || hint === 'donut') return 'donut';
  if (hint === 'scatter') return 'scatter';
  if (hint === 'table') return 'table';

  const { xCol } = detectColumns(rows, chartConfig);
  if (xCol && /date|month|year|day|time|ngay|thang/i.test(xCol)) {
    return 'line';
  }
  return 'bar';
}

export function renderDataTable(tableEl, rows) {
  if (!tableEl) return;
  tableEl.innerHTML = '';
  if (!rows || rows.length === 0) {
    tableEl.innerHTML = '<tbody><tr><td style="padding:16px; color:#6c7582;">Không có dữ liệu bảng.</td></tr></tbody>';
    return;
  }

  const keys = Object.keys(rows[0]);
  const thead = document.createElement('thead');
  const hr = document.createElement('tr');
  keys.forEach((k) => {
    const th = document.createElement('th');
    th.textContent = k;
    hr.appendChild(th);
  });
  thead.appendChild(hr);

  const tbody = document.createElement('tbody');
  rows.forEach((row) => {
    const tr = document.createElement('tr');
    keys.forEach((k) => {
      const td = document.createElement('td');
      const v = row[k];
      if (typeof v === 'number') {
        td.textContent = Number.isInteger(v)
          ? v.toLocaleString('vi-VN')
          : v.toLocaleString('vi-VN', { maximumFractionDigits: 2 });
      } else {
        td.textContent = v ?? '—';
      }
      tr.appendChild(td);
    });
    tbody.appendChild(tr);
  });

  tableEl.appendChild(thead);
  tableEl.appendChild(tbody);
}

export function renderEvidenceVisual({ chartContainer, tableWrap, tableEl, rows, mode, chartConfig }) {
  renderDataTable(tableEl, rows);

  if (mode === 'table') {
    chartContainer.style.display = 'none';
    tableWrap.classList.add('show');
    return;
  }

  tableWrap.classList.remove('show');
  chartContainer.style.display = 'block';

  if (!rows || rows.length === 0) {
    chartContainer.innerHTML = `
      <div class="chart-empty">
        <strong>Không có dòng dữ liệu để vẽ biểu đồ</strong>
        <span>Kiểm tra câu lệnh SQL hoặc nhật ký Guardrails bên dưới.</span>
      </div>`;
    return;
  }

  if (typeof window.Plotly === 'undefined') {
    chartContainer.innerHTML = `
      <div class="chart-empty">
        <strong>Đang tải thư viện Plotly.js...</strong>
        <span>Bạn vẫn có thể bấm tab <b>Bảng</b> để xem toàn bộ số liệu.</span>
      </div>`;
    return;
  }

  const { xCol, yCol, y2Col } = detectColumns(rows, chartConfig);
  const xVals = rows.map((r) => r[xCol]);
  const yVals = rows.map((r) => Number(r[yCol]) || 0);

  let traces = [];
  const baseLayout = {
    margin: { t: 18, r: 20, b: 48, l: 58 },
    paper_bgcolor: 'rgba(0,0,0,0)',
    plot_bgcolor: 'rgba(0,0,0,0)',
    font: { family: 'Inter, -apple-system, sans-serif', size: 12, color: '#14171a' },
    hoverlabel: { bgcolor: '#14171a', font: { color: '#ffffff', size: 12 } },
    xaxis: { gridcolor: '#eceff2', zeroline: false, automargin: true },
    yaxis: { gridcolor: '#eceff2', zeroline: false, automargin: true },
  };

  if (mode === 'bar') {
    traces = [
      {
        type: 'bar',
        x: xVals,
        y: yVals,
        marker: {
          color: xVals.map((_, idx) => (idx === 0 ? '#c84b31' : idx % 2 === 0 ? '#1e6b52' : '#2f4858')),
          line: { width: 0 },
        },
        hovertemplate: `<b>%{x}</b><br>${yCol}: %{y:,.2f}<extra></extra>`,
      },
    ];
  } else if (mode === 'line') {
    traces = [
      {
        type: 'scatter',
        mode: 'lines+markers',
        x: xVals,
        y: yVals,
        fill: 'tozeroy',
        fillcolor: 'rgba(200, 75, 49, 0.10)',
        line: { color: '#c84b31', width: 2.8, shape: 'spline' },
        marker: { color: '#14171a', size: 7, line: { color: '#ffffff', width: 1.5 } },
        hovertemplate: `<b>%{x}</b><br>${yCol}: %{y:,.2f}<extra></extra>`,
      },
    ];
  } else if (mode === 'donut') {
    const sliceCount = Math.min(rows.length, 8);
    traces = [
      {
        type: 'pie',
        hole: 0.52,
        labels: xVals.slice(0, sliceCount),
        values: yVals.slice(0, sliceCount),
        marker: { colors: PALETTE },
        textinfo: 'label+percent',
        textposition: 'outside',
        hovertemplate: `<b>%{label}</b><br>${yCol}: %{value:,.2f} (%{percent})<extra></extra>`,
      },
    ];
    baseLayout.showlegend = false;
    baseLayout.margin = { t: 24, r: 24, b: 24, l: 24 };
  } else if (mode === 'scatter') {
    const sx = y2Col ? rows.map((r) => Number(r[y2Col]) || 0) : xVals;
    const xLabel = y2Col || xCol;
    traces = [
      {
        type: 'scatter',
        mode: 'markers',
        x: sx,
        y: yVals,
        text: xVals,
        marker: {
          size: 13,
          color: yVals,
          colorscale: [
            [0, '#1e6b52'],
            [0.5, '#b46d12'],
            [1, '#c84b31'],
          ],
          line: { color: '#ffffff', width: 1.5 },
        },
        hovertemplate: `<b>%{text}</b><br>${xLabel}: %{x}<br>${yCol}: %{y:,.2f}<extra></extra>`,
      },
    ];
    baseLayout.xaxis.title = { text: xLabel, font: { size: 11, color: '#6c7582' } };
    baseLayout.yaxis.title = { text: yCol, font: { size: 11, color: '#6c7582' } };
  }

  chartContainer.innerHTML = '';
  window.Plotly.newPlot(chartContainer, traces, baseLayout, {
    responsive: true,
    displayModeBar: true,
    displaylogo: false,
    modeBarButtonsToRemove: ['lasso2d', 'select2d'],
  });
}
