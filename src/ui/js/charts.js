// src/ui/js/charts.js — Executive Editorial BI Chart Engine (Plotly.js 5-Mode + Smooth Sparkline SVG)

const EDITORIAL_PALETTE = [
  '#1e6b52', // Deep Pine
  '#d94f30', // Editorial Vermilion
  '#2a8c82', // Ocean Teal
  '#d48a1f', // Warm Amber
  '#3b5b76', // Steel Slate
  '#6e5494', // Muted Plum
  '#4fa383', // Sage Mint
  '#8c96a4', // Cool Pewter
];

function formatCompact(val) {
  const num = Number(val);
  if (Number.isNaN(num)) return String(val ?? '—');
  const abs = Math.abs(num);
  if (abs >= 1_000_000_000) return `${(num / 1_000_000_000).toFixed(2).replace('.', ',')}B`;
  if (abs >= 1_000_000) return `${(num / 1_000_000).toFixed(2).replace('.', ',')}M`;
  if (abs >= 10_000) return `${(num / 1_000).toFixed(1).replace('.', ',')}K`;
  if (Number.isInteger(num)) return num.toLocaleString('vi-VN');
  return num.toLocaleString('vi-VN', { maximumFractionDigits: 2 });
}

function prettifyCol(col) {
  if (!col) return '';
  return String(col)
    .replace(/_/g, ' ')
    .replace(/\b\w/g, (c) => c.toUpperCase());
}

function truncateLabel(text, maxLen = 18) {
  const s = String(text ?? '');
  return s.length > maxLen ? `${s.slice(0, maxLen - 1)}…` : s;
}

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
  const right = 326;
  const top = 12;
  const bottom = 52;
  const stepX = (right - left) / (points.length - 1);

  const coords = points.map((p, idx) => {
    const x = left + idx * stepX;
    const y = bottom - ((Number(p.value) - min) / span) * (bottom - top);
    return { x: Number(x.toFixed(1)), y: Number(y.toFixed(1)), label: p.label };
  });

  // Smooth cubic Bezier path
  let lineD = `M${coords[0].x},${coords[0].y}`;
  for (let i = 0; i < coords.length - 1; i++) {
    const p0 = coords[i];
    const p1 = coords[i + 1];
    const cx = Number(((p0.x + p1.x) / 2).toFixed(1));
    lineD += ` C${cx},${p0.y} ${cx},${p1.y} ${p1.x},${p1.y}`;
  }

  const first = coords[0];
  const mid = coords[Math.floor(coords.length / 2)];
  const last = coords[coords.length - 1];
  const areaD = `${lineD} L${last.x},${bottom + 4} L${first.x},${bottom + 4} Z`;

  const stroke = isPositive ? '#1e6b52' : '#d94f30';
  const gradId = isPositive ? 'sparkGradPos' : 'sparkGradNeg';
  const shortLbl = (s) => (s && s.length > 7 ? s.slice(2, 7) : s || '');

  svgEl.innerHTML = `
    <defs>
      <linearGradient id="${gradId}" x1="0" y1="0" x2="0" y2="1">
        <stop offset="0%" stop-color="${stroke}" stop-opacity="0.24" />
        <stop offset="100%" stop-color="${stroke}" stop-opacity="0.01" />
      </linearGradient>
    </defs>
    <path d="${areaD}" fill="url(#${gradId})" />
    <path d="${lineD}" fill="none" stroke="${stroke}" stroke-width="2.6"
          stroke-linecap="round" stroke-linejoin="round" class="spark-line" />
    <circle cx="${last.x}" cy="${last.y}" r="8" fill="${stroke}" opacity="0.16" />
    <circle cx="${last.x}" cy="${last.y}" r="4.2" fill="${stroke}" stroke="#ffffff" stroke-width="1.8" />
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
  if (xCol && /(^|_)(date|month|year|day|time|ngay|thang|nam)(_|$)/i.test(xCol)) {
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
    th.textContent = prettifyCol(k);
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

export function renderEvidenceVisual({
  chartContainer,
  tableWrap,
  tableEl,
  rows,
  mode,
  chartConfig,
  playbooks = {},
}) {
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
  const xFull = rows.map((r) => String(r[xCol] ?? ''));
  const xDisplay = xFull.map((v) => truncateLabel(v, 20));
  const yVals = rows.map((r) => Number(r[yCol]) || 0);
  const totalSum = yVals.reduce((acc, v) => acc + Math.max(0, v), 0) || 1;
  const maxVal = Math.max(...yVals, 0);
  const avgVal = yVals.length ? yVals.reduce((a, b) => a + b, 0) / yVals.length : 0;
  const yLabel = prettifyCol(yCol);
  const xLabel = prettifyCol(xCol);

  let traces = [];
  const baseLayout = {
    margin: { t: 30, r: 24, b: 56, l: 64 },
    paper_bgcolor: 'rgba(0,0,0,0)',
    plot_bgcolor: 'rgba(248, 250, 252, 0.55)',
    font: { family: 'Inter, -apple-system, BlinkMacSystemFont, sans-serif', size: 12, color: '#1e242b' },
    hoverlabel: {
      bgcolor: '#14171a',
      bordercolor: '#2c333a',
      font: { color: '#ffffff', size: 12, family: 'Inter, sans-serif' },
      align: 'left',
    },
    xaxis: {
      showgrid: false,
      zeroline: false,
      automargin: true,
      tickfont: { size: 11.5, color: '#4c5661' },
      linecolor: '#dfe4ea',
      linewidth: 1,
    },
    yaxis: {
      gridcolor: '#e8edf2',
      griddash: 'dot',
      zeroline: false,
      automargin: true,
      tickfont: { size: 11, color: '#6c7582' },
      title: { text: yLabel, font: { size: 11, color: '#6c7582' }, standoff: 10 },
    },
    shapes: [],
    annotations: [],
    transition: { duration: 380, easing: 'cubic-in-out' },
  };

  if (mode === 'bar') {
    const shares = yVals.map((v) => `${((Math.max(0, v) / totalSum) * 100).toFixed(1)}%`);
    const barColors = yVals.map((v, idx) => {
      if (v === maxVal && maxVal > 0) return '#d94f30'; // Highlight dẫn đầu bằng Vermilion nổi bật
      const tones = ['#1e6b52', '#267d62', '#319074', '#43a286', '#5cb298', '#78c1ab'];
      return tones[idx % tones.length];
    });

    traces = [
      {
        type: 'bar',
        x: xDisplay,
        y: yVals,
        customdata: xFull.map((lbl, i) => [lbl, shares[i]]),
        text: yVals.length <= 14 ? yVals.map((v) => formatCompact(v)) : undefined,
        textposition: 'outside',
        textfont: { size: 11, color: '#2b323b', weight: 600 },
        cliponaxis: false,
        marker: {
          color: barColors,
          cornerradius: 8,
          opacity: 0.94,
          line: { width: 0 },
        },
        hovertemplate: `<b>%{customdata[0]}</b><br>${yLabel}: <b>%{y:,.2f}</b><br>Tỷ trọng: <b>%{customdata[1]}</b><extra></extra>`,
      },
    ];

    baseLayout.bargap = yVals.length <= 6 ? 0.36 : 0.24;
    if (maxVal > 0) {
      baseLayout.yaxis.range = [0, maxVal * 1.18];
    }

    // Đường chuẩn trung bình tinh tế
    if (yVals.length >= 3 && avgVal > 0) {
      baseLayout.shapes.push({
        type: 'line',
        xref: 'paper',
        x0: 0,
        x1: 1,
        yref: 'y',
        y0: avgVal,
        y1: avgVal,
        line: { color: '#9aa4b0', width: 1.4, dash: 'dash' },
      });
      baseLayout.annotations.push({
        xref: 'paper',
        x: 0.99,
        yref: 'y',
        y: avgVal,
        xanchor: 'right',
        yanchor: 'bottom',
        text: `TB: ${formatCompact(avgVal)}`,
        showarrow: false,
        font: { size: 10.5, color: '#5c6672' },
        bgcolor: 'rgba(255,255,255,0.85)',
        borderpad: 3,
      });
    }
  } else if (mode === 'line') {
    traces = [
      {
        type: 'scatter',
        mode: 'lines+markers',
        name: yLabel,
        x: xFull,
        y: yVals,
        fill: 'tozeroy',
        fillcolor: 'rgba(30, 107, 82, 0.11)',
        line: { color: '#1e6b52', width: 3, shape: 'spline', smoothing: 0.85 },
        marker: {
          color: '#1e6b52',
          size: yVals.length > 24 ? 5 : 8,
          line: { color: '#ffffff', width: 2 },
        },
        hovertemplate: `<b>%{x}</b><br>${yLabel}: <b>%{y:,.2f}</b><extra></extra>`,
      },
    ];

    // Phủ thêm điểm bất thường Z-Score (nếu Python Playbooks phát hiện)
    const anoms = playbooks?.anomalies?.anomalies || [];
    if (anoms.length > 0) {
      const aX = [];
      const aY = [];
      const aText = [];
      anoms.forEach((a) => {
        const idx = xFull.findIndex((lbl) => lbl === String(a.period));
        if (idx !== -1) {
          aX.push(xFull[idx]);
          aY.push(yVals[idx]);
          aText.push(`Bất thường Z=${a.z_score} (${a.pct_vs_mean > 0 ? '+' : ''}${a.pct_vs_mean}%)`);
        }
      });
      if (aX.length > 0) {
        traces.push({
          type: 'scatter',
          mode: 'markers',
          name: 'Điểm bất thường (Z-Score)',
          x: aX,
          y: aY,
          text: aText,
          marker: {
            color: '#d94f30',
            size: 12,
            symbol: 'diamond',
            line: { color: '#ffffff', width: 2 },
          },
          hovertemplate: `<b>%{x}</b><br>%{text}<br>${yLabel}: <b>%{y:,.2f}</b><extra></extra>`,
        });
      }
    }

    // Phủ thêm đường dự báo OLS 3 kỳ tiếp theo (nếu Python Forecast có dữ liệu)
    const fc = playbooks?.forecast;
    if (fc?.next_periods_forecast?.length && xFull.length >= 4) {
      const fcX = [xFull[xFull.length - 1], ...fc.next_periods_forecast.map((_, i) => `Dự báo +${i + 1}`)];
      const fcY = [yVals[yVals.length - 1], ...fc.next_periods_forecast];
      traces.push({
        type: 'scatter',
        mode: 'lines+markers',
        name: `Dự báo OLS (R²=${fc.r2})`,
        x: fcX,
        y: fcY,
        line: { color: '#d48a1f', width: 2.4, dash: 'dot' },
        marker: { color: '#d48a1f', size: 7, symbol: 'circle-open', line: { width: 2 } },
        hovertemplate: `<b>%{x}</b><br>Dự báo ${yLabel}: <b>%{y:,.2f}</b><extra></extra>`,
      });
    }

    baseLayout.showlegend = traces.length > 1;
    baseLayout.legend = { orientation: 'h', y: 1.13, x: 0, font: { size: 11 } };
    baseLayout.hovermode = 'x unified';
  } else if (mode === 'donut') {
    const sliceCount = Math.min(rows.length, 8);
    const labels = xFull.slice(0, sliceCount);
    const values = yVals.slice(0, sliceCount);
    const sliceTotal = values.reduce((a, b) => a + Math.max(0, b), 0);

    traces = [
      {
        type: 'pie',
        hole: 0.60,
        labels,
        values,
        pull: values.map((_, i) => (i === 0 ? 0.045 : 0)),
        marker: {
          colors: EDITORIAL_PALETTE,
          line: { color: '#ffffff', width: 2.5 },
        },
        textinfo: 'percent',
        textposition: 'inside',
        insidetextfont: { color: '#ffffff', size: 11.5, weight: 700 },
        hovertemplate: `<b>%{label}</b><br>${yLabel}: <b>%{value:,.2f}</b> (%{percent})<extra></extra>`,
      },
    ];

    baseLayout.plot_bgcolor = 'rgba(0,0,0,0)';
    baseLayout.showlegend = true;
    baseLayout.legend = {
      orientation: 'h',
      y: -0.08,
      x: 0.5,
      xanchor: 'center',
      font: { size: 11, color: '#3b434d' },
    };
    baseLayout.margin = { t: 16, r: 16, b: 52, l: 16 };
    baseLayout.annotations.push({
      text: `<span style="font-size:11px;color:#6c7582;">Tổng ${yLabel}</span><br><b>${formatCompact(sliceTotal)}</b>`,
      x: 0.5,
      y: 0.5,
      showarrow: false,
      font: { size: 17, color: '#14171a' },
    });
  } else if (mode === 'scatter') {
    const sx = y2Col ? rows.map((r) => Number(r[y2Col]) || 0) : xDisplay;
    const sxLabel = prettifyCol(y2Col || xCol);
    const sizes = yVals.map((v) => {
      if (maxVal <= 0) return 14;
      return Math.round(12 + (Math.max(0, v) / maxVal) * 20);
    });

    traces = [
      {
        type: 'scatter',
        mode: 'markers',
        x: sx,
        y: yVals,
        text: xFull,
        marker: {
          size: sizes,
          color: yVals,
          opacity: 0.85,
          colorscale: [
            [0, '#4fa383'],
            [0.5, '#d48a1f'],
            [1, '#d94f30'],
          ],
          line: { color: '#ffffff', width: 2 },
        },
        hovertemplate: `<b>%{text}</b><br>${sxLabel}: <b>%{x}</b><br>${yLabel}: <b>%{y:,.2f}</b><extra></extra>`,
      },
    ];
    baseLayout.xaxis.title = { text: sxLabel, font: { size: 11, color: '#6c7582' } };
  }

  chartContainer.innerHTML = '';
  window.Plotly.newPlot(chartContainer, traces, baseLayout, {
    responsive: true,
    displayModeBar: 'hover',
    displaylogo: false,
    modeBarButtonsToRemove: ['lasso2d', 'select2d', 'autoScale2d'],
  });
}
