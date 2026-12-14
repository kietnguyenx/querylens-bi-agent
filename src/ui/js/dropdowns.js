// src/ui/js/dropdowns.js — Custom architectural popover dropdown controller

export function initDropdowns({ onDatasetSelect, onModelSelect, onOpenUpload }) {
  const ddDataset = document.getElementById('ddDataset');
  const ddModel = document.getElementById('ddModel');

  function closeAll() {
    document.querySelectorAll('.custom-dd.open').forEach((dd) => {
      dd.classList.remove('open');
      dd.querySelector('.dd-trigger')?.setAttribute('aria-expanded', 'false');
    });
  }

  function wireToggle(container) {
    const trigger = container?.querySelector('.dd-trigger');
    if (!trigger) return;
    trigger.addEventListener('click', (e) => {
      e.stopPropagation();
      const wasOpen = container.classList.contains('open');
      closeAll();
      if (!wasOpen) {
        container.classList.add('open');
        trigger.setAttribute('aria-expanded', 'true');
      }
    });
  }

  wireToggle(ddDataset);
  wireToggle(ddModel);

  // Wire Model selection
  ddModel?.querySelectorAll('.dd-option').forEach((btn) => {
    btn.addEventListener('click', () => {
      const value = btn.dataset.value;
      const label = btn.dataset.label;
      const mode = btn.dataset.mode;

      document.getElementById('modelTriggerLabel').textContent = label;
      const dot = document.getElementById('modelDot');
      if (dot) {
        dot.style.background = mode === 'local' ? 'var(--vermilion)' : 'var(--ochre)';
      }
      ddModel.querySelectorAll('.dd-option').forEach((o) => {
        o.classList.toggle('selected', o.dataset.value === value);
      });
      closeAll();
      onModelSelect?.(value, label);
    });
  });

  document.addEventListener('click', closeAll);
  document.addEventListener('keydown', (e) => {
    if (e.key === 'Escape') closeAll();
  });

  // Expose helper to hydrate Dataset menu dynamically from /api/dashboard
  return {
    renderDatasetOptions(datasets, activeId) {
      const menu = document.getElementById('dsDropdownMenu');
      if (!menu) return;
      menu.innerHTML = '<div class="dd-section-hdr">Bộ dữ liệu • Metrics Registry</div>';

      datasets.forEach((ds) => {
        const isActive = ds.id === activeId;
        if (isActive) {
          document.getElementById('dsTriggerLabel').textContent = ds.name;
        }
        const btn = document.createElement('button');
        btn.type = 'button';
        btn.className = `dd-option${isActive ? ' selected' : ''}`;
        btn.dataset.value = ds.id;
        btn.innerHTML = `
          <div class="dd-opt-left">
            <div class="dd-opt-icon">
              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2">
                <ellipse cx="12" cy="5" rx="8" ry="3"/>
                <path d="M4 5v14c0 1.66 3.58 3 8 3s8-1.34 8-3V5"/>
                <path d="M4 12c0 1.66 3.58 3 8 3s8-1.34 8-3"/>
              </svg>
            </div>
            <div>
              <div class="dd-opt-title"></div>
              <div class="dd-opt-sub"></div>
            </div>
          </div>
          <svg class="dd-check" width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.6" stroke-linecap="round"><path d="M5 13l4 4L19 7"/></svg>
        `;
        const titleEl = btn.querySelector('.dd-opt-title');
        titleEl.textContent = ds.name + ' ';
        const badgeEl = document.createElement('span');
        badgeEl.className = 'dd-badge';
        badgeEl.textContent = ds.badge || 'Parquet';
        titleEl.appendChild(badgeEl);
        btn.querySelector('.dd-opt-sub').textContent = ds.subtitle || '';

        btn.addEventListener('click', () => {
          closeAll();
          onDatasetSelect?.(ds.id, ds.name);
        });
        menu.appendChild(btn);
      });

      // Nút mở hộp thoại kéo thả file CSV / Parquet ngay dưới danh sách
      const uploadDivider = document.createElement('div');
      uploadDivider.className = 'dd-upload-divider';
      menu.appendChild(uploadDivider);

      const uploadBtn = document.createElement('button');
      uploadBtn.type = 'button';
      uploadBtn.className = 'dd-upload-btn';
      uploadBtn.innerHTML = `
        <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
          <path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/>
          <polyline points="17 8 12 3 7 8"/>
          <line x1="12" y1="3" x2="12" y2="15"/>
        </svg>
        <span>Tải lên .CSV / .Parquet của bạn</span>
      `;
      uploadBtn.addEventListener('click', () => {
        closeAll();
        onOpenUpload?.();
      });
      menu.appendChild(uploadBtn);
    },
  };
}
