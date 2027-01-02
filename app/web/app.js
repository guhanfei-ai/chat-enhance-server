(() => {
  const SECTION_META = {
    observe: { label: '观测' },
    channels: { label: '多通道管理' },
    sync: { label: 'SYNC增强' },
    asr: { label: 'ASR增强' },
    tts: { label: 'TTS增强' },
    lazy: { label: '懒人模式' },
    migration: { label: '数据迁移' },
    security: { label: 'MFA绑定' },
  }

  const PROVIDERS = [
    { key: 'aliyun', name: '阿里云百炼', vendor: 'DashScope' },
    { key: 'volcengine', name: '火山云豆包', vendor: 'Volcengine' },
    { key: 'minimax', name: 'MiniMax 海螺', vendor: 'MiniMax' },
  ]

  const state = {
    challengeToken: '',
    section: 'observe',
    selected: {
      channels: '000',
      sync: 'quota',
      asr: 'policy',
      tts: 'policy',
      lazy: 'basic',
      migration: 'to_mysql',
      security: 'mfa',
    },
    settings: null,
    runtime: null,
    catalog: null,
    channels: [],
    mcpData: null,
    mcpIncludeTokenInPrompt: true,
    migrationStatus: null,
    migrationTestResult: null,
    migrationLastReport: null,
    cosTestResult: null,
    cosLastReport: null,
    mfaSecret: '',
    mfaUri: '',
    mfaQrDataUri: '',
    mfaRecoveryCodes: [],
    mfaActionType: 'disable',
    mfaActionMode: 'normal',
  }

  const $ = (id) => document.getElementById(id)

  function escapeHtml(str) {
    return String(str ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
  }

  function toast(msg) {
    const el = $('toast')
    el.textContent = msg
    el.classList.remove('hidden')
    clearTimeout(toast._t)
    toast._t = setTimeout(() => el.classList.add('hidden'), 2400)
  }

  let _stepUpResolver = null
  let _stepUpSubmitPath = '/api/admin/auth/step-up'

  function promptStepUp(mfaEnabled, hintMsg = '', submitPath = '/api/admin/auth/step-up') {
    return new Promise((resolve, reject) => {
      _stepUpResolver = { resolve, reject }
      _stepUpSubmitPath = submitPath || '/api/admin/auth/step-up'
      const mfaWrap = $('su-mfa-wrap')
      mfaWrap.classList.toggle('hidden', !mfaEnabled)
      $('su-code').required = Boolean(mfaEnabled)
      $('step-up-desc').textContent = hintMsg || (
        mfaEnabled
          ? '已开启 MFA：请输入管理员密码与 6 位动态码（验证通过后 5 分钟内免重复）'
          : '请输入管理员密码以确认敏感操作（验证通过后 5 分钟内免重复）'
      )
      $('su-pwd').value = ''
      $('su-code').value = ''
      $('step-up-err').classList.add('hidden')
      $('step-up-modal').classList.remove('hidden')
      setTimeout(() => $('su-pwd').focus(), 20)
    })
  }

  function closeStepUp(cancelled = true) {
    $('step-up-modal').classList.add('hidden')
    if (cancelled && _stepUpResolver) {
      const r = _stepUpResolver
      _stepUpResolver = null
      r.reject(new Error('已取消安全验证'))
    }
  }

  async function api(path, options = {}, _retried = false) {
    const resp = await fetch(path, {
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', ...(options.headers || {}) },
      ...options,
    })
    const data = await resp.json().catch(() => ({}))
    if (!resp.ok) {
      const errObj = data?.detail?.error
      if (resp.status === 403 && errObj?.code === 'STEP_UP_REQUIRED' && !_retried) {
        await promptStepUp(Boolean(errObj.mfa_enabled), errObj.message || '')
        return api(path, options, true)
      }
      const msg = errObj?.message || data?.detail || `HTTP ${resp.status}`
      throw new Error(typeof msg === 'string' ? msg : JSON.stringify(msg))
    }
    return data
  }

  async function copyText(text, label = '已复制') {
    if (!text) {
      toast('内容为空')
      return
    }
    try {
      await navigator.clipboard.writeText(text)
      toast(label)
    } catch {
      toast('复制失败，请手动选中复制')
    }
  }

  async function pasteInto(inputEl) {
    try {
      const txt = (await navigator.clipboard.readText() || '').trim()
      if (!txt) {
        toast('剪贴板为空')
        return
      }
      inputEl.value = txt
      inputEl.focus()
      toast('已粘贴')
    } catch {
      toast('浏览器未授予剪贴板读取权限，请手动粘贴')
    }
  }

  function downloadTextFile(filename, content) {
    const blob = new Blob([content], { type: 'text/plain;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url
    a.download = filename
    document.body.appendChild(a)
    a.click()
    a.remove()
    setTimeout(() => URL.revokeObjectURL(url), 1000)
  }

  function providerConfigured(key) {
    return Boolean(state.settings?.providers?.[key]?.configured)
  }

  function setCrumb(itemText = '') {
    $('crumb-title').textContent = itemText || SECTION_META[state.section]?.label || ''
  }

  function setCrumbChannel(ch) {
    $('crumb-title').innerHTML = `<span class="ch-id-tag">${escapeHtml(ch.channel_id)}</span><span>${escapeHtml(ch.name)}</span>`
  }

  function renderWhitelistChecks(containerEl, items, selectedList, maxCount = 3) {
    const selectedSet = new Set(selectedList || [])
    containerEl.innerHTML = ''
    for (const item of items) {
      const label = document.createElement('label')
      label.className = 'check'
      const cb = document.createElement('input')
      cb.type = 'checkbox'
      cb.value = item.id
      cb.checked = selectedSet.has(item.id)
      cb.onchange = () => {
        const checked = Array.from(containerEl.querySelectorAll('input:checked'))
        if (checked.length > maxCount) {
          cb.checked = false
          toast(`最多可勾选 ${maxCount} 项`)
        }
      }
      const span = document.createElement('span')
      span.textContent = `${item.provider_name} · ${item.short_label || item.name}`
      label.appendChild(cb)
      label.appendChild(span)
      containerEl.appendChild(label)
    }
  }

  function getCheckedValues(containerEl) {
    return Array.from(containerEl.querySelectorAll('input:checked')).map((el) => el.value)
  }

  function fillSelect(selectEl, items, currentVal, labelFn) {
    selectEl.innerHTML = ''
    for (const item of items) {
      const opt = document.createElement('option')
      opt.value = item.id
      opt.textContent = labelFn(item)
      if (item.id === currentVal) opt.selected = true
      selectEl.appendChild(opt)
    }
  }

  function formatBytes(n) {
    if (!n || n <= 0) return '0 B'
    if (n < 1024) return `${n} B`
    if (n < 1048576) return `${(n / 1024).toFixed(1)} KB`
    return `${(n / 1048576).toFixed(2)} MB`
  }

  function pct(used, limit) {
    if (!limit || limit <= 0) return 0
    return Math.min(100, Math.round((used / limit) * 100))
  }

  function barClass(p) {
    if (p >= 95) return 'bar-fill full'
    if (p >= 75) return 'bar-fill warn'
    return 'bar-fill'
  }

  function syncHash() {
    const hash = state.section === 'observe'
      ? '#observe'
      : `#${state.section}/${encodeURIComponent(state.selected[state.section] || '')}`
    if (window.location.hash !== hash) {
      window.history.replaceState(null, '', hash)
    }
  }

  function restoreFromHash() {
    const raw = (window.location.hash || '').replace(/^#\/?/, '').trim()
    if (!raw) return
    const [sec, subRaw] = raw.split('/')
    if (!SECTION_META[sec]) return
    state.section = sec
    if (sec !== 'observe' && subRaw) {
      state.selected[sec] = decodeURIComponent(subRaw)
    }
  }

  // ---------------- Boot & Refresh ----------------

  async function boot() {
    restoreFromHash()
    const status = await api('/api/admin/auth/status')
    $('login-title').textContent = status.server_name || 'Chat Enhance Server'

    if (!status.authenticated) {
      $('app-view').classList.add('hidden')
      $('login-view').classList.remove('hidden')
      return
    }
    $('login-view').classList.add('hidden')
    $('app-view').classList.remove('hidden')
    await refreshAll()
  }

  async function refreshAll() {
    const [settingsRes, catalogRes, channelsRes, mcpRes] = await Promise.all([
      api('/api/admin/settings'),
      api('/api/admin/catalog'),
      api('/api/admin/channels'),
      api('/api/admin/mcp'),
    ])
    state.settings = settingsRes.settings
    state.runtime = settingsRes.runtime
    state.catalog = catalogRes
    state.channels = channelsRes.items || []
    state.mcpData = mcpRes

    if (!state.channels.some((c) => c.channel_id === state.selected.channels)) {
      state.selected.channels = state.channels[0]?.channel_id || '000'
    }

    renderChrome()
    renderSubnav()
    await renderDetail()
  }

  function renderChrome() {
    const s = state.settings
    $('rail-server-name').textContent = s.site.server_name || 'Chat Enhance Server'
    $('rail-channel-count').textContent = String(state.channels.length)
    $('default-pwd-pill').classList.toggle('hidden', !s.auth.is_default_password)

    document.querySelectorAll('.rail-item').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.section === state.section)
    })
  }

  function switchSection(section, subItemKey = null) {
    state.section = section
    if (subItemKey && section !== 'observe') state.selected[section] = subItemKey
    syncHash()
    renderChrome()
    renderSubnav()
    renderDetail()
  }

  // ---------------- Left 2 Subnav（观测页隐藏，其余页面极简单行） ----------------

  function renderSubnav() {
    const subnavPane = $('subnav-pane')
    if (state.section === 'observe') {
      subnavPane.classList.add('hidden')
      return
    }
    subnavPane.classList.remove('hidden')
    $('subnav-action-wrap').classList.toggle('hidden', state.section !== 'channels')

    const listEl = $('subnav-list')
    listEl.innerHTML = ''

    if (state.section === 'channels') {
      for (const ch of state.channels) {
        const btn = document.createElement('button')
        btn.type = 'button'
        btn.className = `sub-item${state.selected.channels === ch.channel_id ? ' active' : ''}`
        const metaTxt = !ch.is_active ? '停用' : (ch.is_owner ? '主 · 已锁' : (ch.is_locked ? '已锁' : ''))
        const metaCls = !ch.is_active ? 'danger' : ''
        btn.innerHTML = `
          <div class="sub-item-top">
            <span class="sub-item-title"><span class="ch-id-tag">${escapeHtml(ch.channel_id)}</span><span class="sub-item-name">${escapeHtml(ch.name)}</span></span>
            ${metaTxt ? `<span class="sub-item-meta ${metaCls}">${metaTxt}</span>` : ''}
          </div>
          <div class="sub-item-sub">
            <span>${ch.alias ? '@' + escapeHtml(ch.alias) : '无别名'}</span>
            <span class="cap-row">
              <span class="cap-chip${ch.capabilities.sync ? ' on' : ''}">S</span>
              <span class="cap-chip${ch.capabilities.asr ? ' on' : ''}">A</span>
              <span class="cap-chip${ch.capabilities.tts ? ' on' : ''}">T</span>
            </span>
          </div>
        `
        btn.onclick = () => {
          state.selected.channels = ch.channel_id
          syncHash()
          renderSubnav()
          renderDetail()
        }
        listEl.appendChild(btn)
      }
      return
    }

    if (state.section === 'sync') {
      appendSimpleItems(listEl, 'sync', [
        { key: 'quota', title: '同步与限流', sub: `单批 ${state.settings.sync.max_batch_items} · 附件 ${Math.round((state.settings.sync.max_object_bytes || 104857600) / 1048576)}MB` },
        { key: 'site', title: '站点与入口', sub: state.settings.site.public_base_url || '自动推导 Public URL' },
        { key: 'runtime', title: '运行底座', sub: `${state.runtime.db_engine.toUpperCase()} · ${state.runtime.host}:${state.runtime.port}` },
      ])
      return
    }

    if (state.section === 'asr' || state.section === 'tts') {
      const isAsr = state.section === 'asr'
      appendSimpleItems(listEl, state.section, [
        {
          key: 'policy',
          title: isAsr ? '默认 ASR 策略' : '默认 TTS 策略',
          sub: isAsr
            ? `热词 ${(state.settings.voice.hotwords || []).length} 条 · 000 主通道`
            : `语速 ${state.settings.voice.default_tts_rate ?? 1.0}x · 000 主通道`,
        },
      ])
      const grp = document.createElement('div')
      grp.className = 'subnav-group-label'
      grp.textContent = '语音厂商'
      listEl.appendChild(grp)

      appendSimpleItems(
        listEl,
        state.section,
        PROVIDERS.map((p) => {
          const ok = providerConfigured(p.key)
          return { key: p.key, title: p.name, sub: `${p.vendor} · ${ok ? '已配置' : '未配置'}` }
        }),
      )
      return
    }

    if (state.section === 'lazy') {
      const m = state.mcpData?.mcp || {}
      const tools = state.mcpData?.tools || []
      const enabledCnt = tools.filter((t) => t.enabled).length
      const keySub = !m.has_token
        ? '开启后自动签发'
        : (m.token_expired ? '已过期 · 请续期或重置' : (m.token_expires_at ? `到期：${m.token_expires_at.slice(0, 10)}` : '永不过期'))
      appendSimpleItems(listEl, 'lazy', [
        { key: 'basic', title: '基本设置', sub: m.enabled ? 'MCP Server 运行中 · /mcp' : '当前已关闭' },
        { key: 'token', title: 'Key管理', sub: keySub },
        { key: 'tools', title: '工具管理', sub: `已开放 ${enabledCnt} / ${tools.length} 个工具` },
      ])
      return
    }

    if (state.section === 'migration') {
      const grpDb = document.createElement('div')
      grpDb.className = 'subnav-group-label'
      grpDb.textContent = '数据库'
      listEl.appendChild(grpDb)

      appendSimpleItems(listEl, 'migration', [
        { key: 'to_mysql', title: '迁移至MySQL', sub: '从本地 data.db 全量迁入 MySQL' },
        { key: 'to_sqlite', title: '回迁至本地SQLite', sub: '从 MySQL 导出并回迁至 data.db' },
      ])

      const grpCos = document.createElement('div')
      grpCos.className = 'subnav-group-label'
      grpCos.textContent = '附件对象（COS）'
      listEl.appendChild(grpCos)

      appendSimpleItems(listEl, 'migration', [
        { key: 'to_cos', title: '迁移至COS', sub: '本地 ./data/objects 幂等上云' },
        { key: 'from_cos', title: '从COS回迁', sub: '腾讯云 COS 全量回迁至本地目录' },
      ])
      return
    }

    if (state.section === 'security') {
      const a = state.settings.auth
      appendSimpleItems(listEl, 'security', [
        { key: 'mfa', title: 'TOTP 动态验证', sub: a.mfa_enabled ? '已开启保护' : '未开启（默认关闭）' },
        { key: 'password', title: '管理员密码', sub: a.is_default_password ? '仍使用默认密码 123456' : '已修改为自定义密码' },
        { key: 'recovery', title: '安全概览', sub: `剩余恢复码 ${a.recovery_codes_remaining} 个` },
      ])
    }
  }

  function appendSimpleItems(listEl, section, items) {
    for (const item of items) {
      const btn = document.createElement('button')
      btn.type = 'button'
      btn.className = `sub-item${state.selected[section] === item.key ? ' active' : ''}`
      btn.innerHTML = `
        <div class="sub-item-top">
          <span class="sub-item-title">${escapeHtml(item.title)}</span>
          ${item.meta ? `<span class="sub-item-meta ${item.metaCls || ''}">${escapeHtml(item.meta)}</span>` : ''}
        </div>
        ${item.sub ? `<div class="sub-item-sub"><span>${escapeHtml(item.sub)}</span></div>` : ''}
      `
      btn.onclick = () => {
        state.selected[section] = item.key
        syncHash()
        renderSubnav()
        renderDetail()
      }
      listEl.appendChild(btn)
    }
  }

  // ---------------- Detail Router ----------------

  async function renderDetail() {
    const pane = $('detail-pane')
    if (state.section === 'observe') {
      renderObserveDashboard(pane)
    } else if (state.section === 'channels') {
      await renderChannelDetail(pane)
    } else if (state.section === 'sync') {
      renderSyncDetail(pane)
    } else if (state.section === 'asr') {
      renderVoiceSectionDetail(pane, 'asr')
    } else if (state.section === 'tts') {
      renderVoiceSectionDetail(pane, 'tts')
    } else if (state.section === 'lazy') {
      renderLazyMcpDetail(pane)
    } else if (state.section === 'migration') {
      await renderMigrationDetail(pane)
    } else if (state.section === 'security') {
      renderSecurityDetail(pane)
    }
  }

  // --- 0. 观测：无左 2 栏的宽敞全景大面板 ---
  function renderObserveDashboard(pane) {
    setCrumb('')
    const s = state.settings
    const r = state.runtime
    const m = state.mcpData?.mcp || {}
    const totalCh = state.channels.length
    const activeCh = state.channels.filter((c) => c.is_active).length
    const totalDevices = state.channels.reduce((sum, c) => sum + (c.stats?.device_count || 0), 0)
    const totalAsr = state.channels.reduce((sum, c) => sum + (c.stats?.today_asr_count || 0), 0)
    const totalTts = state.channels.reduce((sum, c) => sum + (c.stats?.today_tts_count || 0), 0)
    const readyCount = PROVIDERS.filter((p) => providerConfigured(p.key)).length
    const asrOpt = state.catalog.asr.options.find((x) => x.id === s.voice.default_asr_model)
    const ttsOpt = state.catalog.tts.options.find((x) => x.id === s.voice.default_tts_voice)

    pane.innerHTML = `
      <div class="observe-wrap">
        <!-- 核心指标四宫格 -->
        <section class="kpi-grid">
          <div class="kpi-card">
            <small>活跃通道</small>
            <strong>${activeCh} / ${totalCh}</strong>
            <span class="kpi-sub">含 000 默认通道</span>
          </div>
          <div class="kpi-card">
            <small>已连接设备</small>
            <strong>${totalDevices}</strong>
            <span class="kpi-sub">全部隔离通道合计</span>
          </div>
          <div class="kpi-card">
            <small>今日 ASR 识别</small>
            <strong>${totalAsr}</strong>
            <span class="kpi-sub">累计调用次数</span>
          </div>
          <div class="kpi-card">
            <small>今日 TTS 合成</small>
            <strong>${totalTts}</strong>
            <span class="kpi-sub">累计调用次数</span>
          </div>
        </section>

        <!-- 中部主双栏：左侧通道水位 + 右侧系统状态与巡检 -->
        <section class="observe-split">
          <div class="card">
            <div class="card-head">
              <h3>通道水位</h3>
              <div class="row-gap">
                <button type="button" class="btn btn-sm btn-ghost" id="obs-go-channels">全部管理</button>
                <button type="button" class="btn btn-sm btn-primary" id="obs-new-channel">+ 新建通道</button>
              </div>
            </div>
            <div class="flat-list">
              ${state.channels.map((ch) => {
                const pDev = pct(ch.stats.device_count, ch.limits.max_devices)
                const pAsr = pct(ch.stats.today_asr_count, ch.limits.daily_asr_limit)
                const pTts = pct(ch.stats.today_tts_count, ch.limits.daily_tts_limit)
                return `
                  <div class="meter-item" data-open-ch="${escapeHtml(ch.channel_id)}">
                    <div class="meter-head">
                      <div class="row-gap">
                        <span class="ch-id-tag">${escapeHtml(ch.channel_id)}</span>
                        <strong>${escapeHtml(ch.name)}</strong>
                        ${ch.alias ? `<span class="muted">@${escapeHtml(ch.alias)}</span>` : ''}
                        ${ch.is_locked ? '<span class="badge">已锁定</span>' : ''}
                        ${!ch.is_active ? '<span class="badge badge-danger">停用</span>' : ''}
                      </div>
                      <span class="cap-row">
                        <span class="cap-chip${ch.capabilities.sync ? ' on' : ''}">SYNC</span>
                        <span class="cap-chip${ch.capabilities.asr ? ' on' : ''}">ASR</span>
                        <span class="cap-chip${ch.capabilities.tts ? ' on' : ''}">TTS</span>
                      </span>
                    </div>
                    <div class="meter-bars">
                      <div class="meter-cell">
                        <div class="meter-label"><span>设备</span><b>${ch.stats.device_count} / ${ch.limits.max_devices || '∞'}</b></div>
                        <div class="bar-track"><div class="${barClass(pDev)}" style="width:${ch.limits.max_devices ? pDev : 0}%"></div></div>
                      </div>
                      <div class="meter-cell">
                        <div class="meter-label"><span>今日 ASR</span><b>${ch.stats.today_asr_count} / ${ch.limits.daily_asr_limit || '∞'}</b></div>
                        <div class="bar-track"><div class="${barClass(pAsr)}" style="width:${ch.limits.daily_asr_limit ? pAsr : 0}%"></div></div>
                      </div>
                      <div class="meter-cell">
                        <div class="meter-label"><span>今日 TTS</span><b>${ch.stats.today_tts_count} / ${ch.limits.daily_tts_limit || '∞'}</b></div>
                        <div class="bar-track"><div class="${barClass(pTts)}" style="width:${ch.limits.daily_tts_limit ? pTts : 0}%"></div></div>
                      </div>
                    </div>
                  </div>
                `
              }).join('')}
            </div>
          </div>

          <div class="card">
            <div class="card-head">
              <h3>运行与安全状态</h3>
              <span class="badge">${escapeHtml(r.db_engine.toUpperCase())} · :${r.port}</span>
            </div>
            <div class="flat-list">
              <div class="flat-row clickable" data-obs-go="security:password">
                <div>
                  <div>管理员密码</div>
                  <div class="muted">${s.auth.is_default_password ? '当前仍为初始密码' : '已修改为自定义密码'}</div>
                </div>
                <span class="badge ${s.auth.is_default_password ? 'badge-danger' : 'badge-ok'}">${s.auth.is_default_password ? '待修改' : '正常'}</span>
              </div>
              <div class="flat-row clickable" data-obs-go="security:mfa">
                <div>
                  <div>MFA 二次验证</div>
                  <div class="muted">${s.auth.mfa_enabled ? `剩余 ${s.auth.recovery_codes_remaining} 个恢复码` : 'TOTP 动态验证码'}</div>
                </div>
                <span class="badge ${s.auth.mfa_enabled ? 'badge-ok' : ''}">${s.auth.mfa_enabled ? '已开启' : '未开启'}</span>
              </div>
              <div class="flat-row clickable" data-obs-go="lazy:basic">
                <div>
                  <div>懒人模式 · MCP</div>
                  <div class="muted">${m.enabled ? '/mcp 服务开放中' : '允许 AI 接管本站点'}</div>
                </div>
                <span class="badge ${m.enabled ? 'badge-ok' : ''}">${m.enabled ? '运行中' : '未开启'}</span>
              </div>
              <div class="flat-row clickable" data-obs-go="sync:site">
                <div>
                  <div>访问基地址</div>
                  <div class="muted">${escapeHtml(s.site.public_base_url || '按请求 Host 自动推导')}</div>
                </div>
                <span class="badge">${s.site.public_base_url ? '已固定' : '自动'}</span>
              </div>
              <div class="flat-row clickable" data-obs-go="migration:to_mysql">
                <div>
                  <div>数据引擎</div>
                  <div class="muted">${escapeHtml(r.host)}:${r.port} · ${escapeHtml(r.db_engine.toUpperCase())}</div>
                </div>
                <span class="badge">可互迁</span>
              </div>
            </div>
          </div>
        </section>

        <!-- 底部横条：语音厂商与主通道默认策略 -->
        <section class="card">
          <div class="card-head">
            <h3>语音厂商与默认策略（${readyCount} / 3 就绪）</h3>
            <span class="muted">默认 ASR：${escapeHtml(asrOpt ? asrOpt.name : s.voice.default_asr_model)} · 默认 TTS：${escapeHtml(ttsOpt ? ttsOpt.name : s.voice.default_tts_voice)}</span>
          </div>
          <div class="vendor-grid">
            ${PROVIDERS.map((p) => {
              const ok = providerConfigured(p.key)
              const cfg = s.providers[p.key]
              return `
                <div class="vendor-col">
                  <div class="sub-item-top">
                    <strong>${escapeHtml(p.name)}</strong>
                    <span class="badge ${ok ? 'badge-ok' : ''}">${ok ? '已就绪' : '未配置'}</span>
                  </div>
                  <div class="muted">${ok ? escapeHtml(cfg.api_key_masked || cfg.auth_mode || '已配置') : p.vendor}</div>
                  <div class="row-gap" style="margin-top:4px;">
                    <button type="button" class="btn btn-sm" data-goto-asr="${p.key}">ASR</button>
                    <button type="button" class="btn btn-sm" data-goto-tts="${p.key}">TTS</button>
                  </div>
                </div>
              `
            }).join('')}
          </div>
        </section>
      </div>
    `

    $('obs-go-channels').onclick = () => switchSection('channels')
    $('obs-new-channel').onclick = openCreateChannelModal
    pane.querySelectorAll('[data-open-ch]').forEach((row) => {
      row.onclick = () => switchSection('channels', row.dataset.openCh)
    })
    pane.querySelectorAll('[data-obs-go]').forEach((row) => {
      const [sec, sub] = row.dataset.obsGo.split(':')
      row.onclick = () => switchSection(sec, sub)
    })
    pane.querySelectorAll('[data-goto-asr]').forEach((b) => {
      b.onclick = () => switchSection('asr', b.dataset.gotoAsr)
    })
    pane.querySelectorAll('[data-goto-tts]').forEach((b) => {
      b.onclick = () => switchSection('tts', b.dataset.gotoTts)
    })
  }

  // --- 1. 多通道管理详情 ---
  async function renderChannelDetail(pane) {
    const ch = state.channels.find((c) => c.channel_id === state.selected.channels) || state.channels[0]
    if (!ch) {
      setCrumb('暂无通道')
      pane.innerHTML = '<div class="detail-wrap"><div class="card"><p class="muted">暂无可用通道</p></div></div>'
      return
    }
    setCrumbChannel(ch)

    pane.innerHTML = `
      <div class="detail-wrap">
        <div class="detail-header">
          <h1>
            <span class="ch-id-tag ch-id-tag-lg">${escapeHtml(ch.channel_id)}</span>
            <span>${escapeHtml(ch.name)}</span>
            ${ch.alias ? `<span class="badge">@${escapeHtml(ch.alias)}</span>` : ''}
            ${ch.is_active ? '<span class="badge badge-ok">启用中</span>' : '<span class="badge badge-danger">已停用</span>'}
            ${ch.is_locked ? '<span class="badge">已锁定</span>' : ''}
          </h1>
          ${!ch.is_owner || ch.deletable ? `
          <div class="row-gap">
            ${!ch.is_owner ? (ch.is_locked
              ? '<button type="button" class="btn btn-sm" id="act-unlock-ch">解锁</button>'
              : '<button type="button" class="btn btn-sm" id="act-lock-ch">锁定</button>') : ''}
            ${!ch.is_owner ? `<button type="button" class="btn btn-sm" id="act-toggle-active" ${ch.is_locked && ch.is_active ? 'disabled title="通道已锁定，请先解锁后再停用"' : ''}>${ch.is_active ? '停用' : '启用'}</button>` : ''}
            ${ch.deletable ? `<button type="button" class="btn btn-sm btn-danger-outline" id="act-delete-ch" ${ch.is_locked ? 'disabled title="通道已锁定，请先解锁后再删除"' : ''}>删除</button>` : ''}
          </div>` : ''}
        </div>

        <section class="card">
          <div class="card-head">
            <h3>客户端接入凭证</h3>
            <span class="muted">设备 ${ch.stats.device_count}/${ch.limits.max_devices || '∞'} · 今日 ASR ${ch.stats.today_asr_count}/${ch.limits.daily_asr_limit || '∞'} · TTS ${ch.stats.today_tts_count}/${ch.limits.daily_tts_limit || '∞'}</span>
          </div>
          <div class="flat-list">
            <div class="flat-row">
              <div class="cred-main">
                <span class="cred-label">通道地址</span>
                <div class="cred-val">${escapeHtml(ch.endpoints.base)}</div>
              </div>
              <button type="button" class="btn btn-sm" id="copy-ch-url">复制</button>
            </div>
            <div class="flat-row">
              <div class="cred-main">
                <span class="cred-label">访问 Token</span>
                <div class="cred-val">${escapeHtml(ch.token_preview)}</div>
              </div>
              <div class="row-gap">
                <button type="button" class="btn btn-sm" id="copy-ch-token">复制完整 Token</button>
                <button type="button" class="btn btn-sm" id="act-rotate-token">重新生成</button>
              </div>
            </div>
            <div class="flat-row">
              <div class="cred-main">
                <span class="cred-label">16 位激活码</span>
                <div class="cred-val">${escapeHtml(ch.activation_code || '-')}</div>
              </div>
              <div class="row-gap">
                <button type="button" class="btn btn-sm" id="copy-ch-code">复制</button>
                <button type="button" class="btn btn-sm" id="act-rotate-code">重新生成</button>
              </div>
            </div>
          </div>
        </section>

        <form id="edit-channel-form" class="card stack">
          <div class="card-head" style="margin-bottom:0;">
            <h3>通道属性与配额</h3>
          </div>

          <div class="two-col">
            <label class="field">
              <span>通道编号（固定锚点）</span>
              <input type="text" value="${escapeHtml(ch.channel_id)}" disabled class="mono" />
            </label>
            <label class="field">
              <span>通道别名（可随时修改）</span>
              <input id="ed-alias" type="text" value="${escapeHtml(ch.alias || '')}" placeholder="如 default / family" maxlength="32" />
            </label>
          </div>

          <div class="two-col">
            <label class="field">
              <span>显示名称</span>
              <input id="ed-name" type="text" value="${escapeHtml(ch.name)}" required maxlength="64" />
            </label>
            <label class="field">
              <span>备注</span>
              <input id="ed-note" type="text" value="${escapeHtml(ch.note || '')}" maxlength="300" />
            </label>
          </div>

          <div class="switch-row">
            <label class="check"><input type="checkbox" id="ed-sync" ${ch.capabilities.sync ? 'checked' : ''} /> 开通 SYNC</label>
            <label class="check"><input type="checkbox" id="ed-asr" ${ch.capabilities.asr ? 'checked' : ''} /> 开通 ASR</label>
            <label class="check"><input type="checkbox" id="ed-tts" ${ch.capabilities.tts ? 'checked' : ''} /> 开通 TTS</label>
          </div>

          <div class="three-col">
            <label class="field">
              <span>最大设备数（0=不限）</span>
              <input id="ed-max-devices" type="number" min="0" max="50" value="${ch.limits.max_devices}" />
            </label>
            <label class="field">
              <span>每日 ASR 上限（0=不限）</span>
              <input id="ed-daily-asr" type="number" min="0" max="100000" value="${ch.limits.daily_asr_limit}" />
            </label>
            <label class="field">
              <span>每日 TTS 上限（0=不限）</span>
              <input id="ed-daily-tts" type="number" min="0" max="100000" value="${ch.limits.daily_tts_limit}" />
            </label>
          </div>

          <div class="two-col">
            <label class="field">
              <span>默认 ASR 模型</span>
              <select id="ed-asr-model"></select>
            </label>
            <label class="field">
              <span>默认 TTS 音色</span>
              <select id="ed-tts-voice"></select>
            </label>
          </div>

          ${ch.is_owner ? `
            <div class="callout">主通道 000 默认拥有全部 ASR 模型与 TTS 音色权限。</div>
          ` : `
            <div class="field">
              <span>允许的 ASR 模型白名单（1~3 项）</span>
              <div id="ed-asr-allowed" class="check-grid"></div>
            </div>
            <div class="field">
              <span>允许的 TTS 音色白名单（1~3 项）</span>
              <div id="ed-tts-allowed" class="check-grid"></div>
            </div>
          `}

          <div class="card-foot">
            <button type="submit" class="btn btn-primary">保存通道配置</button>
          </div>
        </form>

        <section class="card">
          <div class="card-head">
            <h3>已连接设备（${ch.stats.device_count}）</h3>
            <button type="button" class="btn btn-sm btn-ghost" id="reload-devices-btn">刷新</button>
          </div>
          <div id="inline-devices-list" class="flat-list"><p class="muted">加载中...</p></div>
        </section>
      </div>
    `

    const defaultAsr = ch.asr?.model || state.settings.voice.default_asr_model
    const defaultTts = ch.tts?.voice || state.settings.voice.default_tts_voice
    fillSelect($('ed-asr-model'), state.catalog.asr.options, defaultAsr, (x) => `${x.provider_name} · ${x.name}`)
    fillSelect($('ed-tts-voice'), state.catalog.tts.options, defaultTts, (x) => `${x.provider_name} · ${x.name}`)
    if (!ch.is_owner) {
      renderWhitelistChecks($('ed-asr-allowed'), state.catalog.asr.options, ch.asr?.allowed_models || [defaultAsr], 3)
      renderWhitelistChecks($('ed-tts-allowed'), state.catalog.tts.options, ch.tts?.allowed_voices || [defaultTts], 3)
    }

    $('copy-ch-url').onclick = () => copyText(ch.endpoints.base, '已复制通道地址')
    $('copy-ch-token').onclick = () => copyText(ch.token || '', '已复制完整 Token')
    $('copy-ch-code').onclick = () => copyText(ch.activation_code || '', '已复制激活码')

    $('act-rotate-token').onclick = async () => {
      if (!confirm(`确认重新生成通道 ${ch.channel_id} 的访问 Token？旧 Token 将立即失效。`)) return
      try {
        await api(`/api/admin/channels/${ch.channel_id}/rotate-token`, { method: 'POST' })
        toast('Token 已重新生成')
        await refreshAll()
      } catch (err) { toast(err.message) }
    }

    $('act-rotate-code').onclick = async () => {
      if (!confirm(`确认重新生成通道 ${ch.channel_id} 的 16 位激活码？旧激活码将立即失效。`)) return
      try {
        await api(`/api/admin/channels/${ch.channel_id}/rotate-activation-code`, { method: 'POST' })
        toast('激活码已重新生成')
        await refreshAll()
      } catch (err) { toast(err.message) }
    }

    if ($('act-lock-ch')) {
      $('act-lock-ch').onclick = async () => {
        try {
          await api(`/api/admin/channels/${ch.channel_id}/lock`, { method: 'POST' })
          toast('通道已锁定，停用与删除已禁用')
          await refreshAll()
        } catch (err) { toast(err.message) }
      }
    }

    if ($('act-unlock-ch')) {
      $('act-unlock-ch').onclick = async () => {
        const mfaOn = Boolean(state.settings?.auth?.mfa_enabled)
        try {
          await promptStepUp(
            mfaOn,
            mfaOn
              ? `解锁通道 ${ch.channel_id} 需要验证管理员密码与 6 位 MFA 动态码（或恢复码）`
              : `解锁通道 ${ch.channel_id} 需要验证管理员密码`,
            `/api/admin/channels/${ch.channel_id}/unlock`,
          )
          toast('通道已解锁')
          await refreshAll()
        } catch (err) {
          if (err.message !== '已取消安全验证') toast(err.message)
        }
      }
    }

    if ($('act-toggle-active')) {
      $('act-toggle-active').onclick = async () => {
        if (ch.is_locked && ch.is_active) {
          toast('通道已锁定，请先解锁后再停用')
          return
        }
        try {
          const next = !ch.is_active
          await api(`/api/admin/channels/${ch.channel_id}`, {
            method: 'PATCH',
            body: JSON.stringify({ is_active: next }),
          })
          toast(next ? '已启用' : '已停用')
          await refreshAll()
        } catch (err) { toast(err.message) }
      }
    }

    if ($('act-delete-ch')) {
      $('act-delete-ch').onclick = async () => {
        if (ch.is_locked) {
          toast('通道已锁定，请先解锁后再删除')
          return
        }
        if (!confirm(`确认删除通道 ${ch.channel_id} (${ch.name})？`)) return
        try {
          await api(`/api/admin/channels/${ch.channel_id}`, { method: 'DELETE' })
          toast('已删除')
          state.selected.channels = '000'
          await refreshAll()
        } catch (err) { toast(err.message) }
      }
    }

    $('edit-channel-form').onsubmit = async (e) => {
      e.preventDefault()
      const chosenAsr = $('ed-asr-model').value
      const chosenTts = $('ed-tts-voice').value
      const asrAllowed = ch.is_owner ? [chosenAsr] : getCheckedValues($('ed-asr-allowed'))
      const ttsAllowed = ch.is_owner ? [chosenTts] : getCheckedValues($('ed-tts-allowed'))
      if (!ch.is_owner && !asrAllowed.includes(chosenAsr)) asrAllowed.unshift(chosenAsr)
      if (!ch.is_owner && !ttsAllowed.includes(chosenTts)) ttsAllowed.unshift(chosenTts)

      try {
        await api(`/api/admin/channels/${ch.channel_id}`, {
          method: 'PATCH',
          body: JSON.stringify({
            alias: $('ed-alias').value.trim() || null,
            name: $('ed-name').value.trim(),
            note: $('ed-note').value.trim(),
            sync_enabled: $('ed-sync').checked,
            asr_enabled: $('ed-asr').checked,
            tts_enabled: $('ed-tts').checked,
            max_devices: Number($('ed-max-devices').value || 0),
            daily_asr_limit: Number($('ed-daily-asr').value || 0),
            daily_tts_limit: Number($('ed-daily-tts').value || 0),
            asr_model: chosenAsr,
            asr_allowed_models: asrAllowed.slice(0, 3),
            tts_voice: chosenTts,
            tts_allowed_voices: ttsAllowed.slice(0, 3),
          }),
        })
        toast('已保存')
        await refreshAll()
      } catch (err) { toast(err.message) }
    }

    $('reload-devices-btn').onclick = () => loadChannelDevicesInline(ch.channel_id)
    await loadChannelDevicesInline(ch.channel_id)
  }

  async function loadChannelDevicesInline(channelId) {
    const host = $('inline-devices-list')
    if (!host) return
    try {
      const res = await api(`/api/admin/channels/${channelId}/devices`)
      const items = res.items || []
      if (state.section !== 'channels' || state.selected.channels !== channelId) return
      if (items.length === 0) {
        host.innerHTML = '<p class="muted">暂无已登记设备</p>'
        return
      }
      host.innerHTML = ''
      for (const dev of items) {
        const row = document.createElement('div')
        row.className = 'flat-row'
        row.innerHTML = `
          <div>
            <strong>${escapeHtml(dev.device_model || dev.device_id || dev.device_key)}</strong>
            <div class="muted">${escapeHtml(dev.os_name || '-')} ${escapeHtml(dev.os_version || '')} · ${escapeHtml(dev.last_ip || '-')} · ${escapeHtml(dev.last_seen_at || '-')}</div>
          </div>
          <button type="button" class="btn btn-sm btn-danger-outline" data-unbind="1">解绑</button>
        `
        row.querySelector('[data-unbind="1"]').onclick = async () => {
          if (!confirm('确认解绑该设备？')) return
          try {
            await api(`/api/admin/channels/${channelId}/devices/${dev.id}`, { method: 'DELETE' })
            toast('已解绑')
            await refreshAll()
          } catch (err) { toast(err.message) }
        }
        host.appendChild(row)
      }
    } catch (err) {
      host.innerHTML = `<p class="error-text">${escapeHtml(err.message)}</p>`
    }
  }

  // --- 2. SYNC 增强详情 ---
  function renderSyncDetail(pane) {
    const key = state.selected.sync
    const s = state.settings
    const r = state.runtime

    if (key === 'quota') {
      setCrumb('同步与限流')
      pane.innerHTML = `
        <div class="detail-wrap">
          <form id="sync-quota-form" class="card stack">
            <div class="two-col">
              <label class="field">
                <span>SYNC 单批最大变更数（20 ~ 1000）</span>
                <input id="sq-max-batch" type="number" min="20" max="1000" value="${s.sync.max_batch_items}" />
              </label>
              <label class="field">
                <span>单附件最大体积（MB，1 ~ 500）</span>
                <input id="sq-max-mb" type="number" min="1" max="500" value="${Math.round((s.sync.max_object_bytes || 104857600) / 1048576)}" />
              </label>
            </div>
            <div class="three-col">
              <label class="field">
                <span>新通道默认设备上限（0=不限）</span>
                <input id="sq-def-devices" type="number" min="0" max="50" value="${s.channels.default_max_devices}" />
              </label>
              <label class="field">
                <span>新通道默认每日 ASR 上限</span>
                <input id="sq-def-asr" type="number" min="0" max="100000" value="${s.channels.default_daily_asr_limit}" />
              </label>
              <label class="field">
                <span>新通道默认每日 TTS 上限</span>
                <input id="sq-def-tts" type="number" min="0" max="100000" value="${s.channels.default_daily_tts_limit}" />
              </label>
            </div>
            <div class="card-foot">
              <button type="submit" class="btn btn-primary">保存</button>
            </div>
          </form>
        </div>
      `
      $('sync-quota-form').onsubmit = async (e) => {
        e.preventDefault()
        try {
          await api('/api/admin/settings', {
            method: 'PATCH',
            body: JSON.stringify({
              sync: {
                max_batch_items: Number($('sq-max-batch').value || 200),
                max_object_bytes: Number($('sq-max-mb').value || 100) * 1024 * 1024,
              },
              channels: {
                default_max_devices: Number($('sq-def-devices').value || 2),
                default_daily_asr_limit: Number($('sq-def-asr').value || 120),
                default_daily_tts_limit: Number($('sq-def-tts').value || 120),
              },
            }),
          })
          toast('已保存')
          await refreshAll()
        } catch (err) { toast(err.message) }
      }
      return
    }

    if (key === 'site') {
      setCrumb('站点与入口')
      pane.innerHTML = `
        <div class="detail-wrap">
          <form id="sync-site-form" class="card stack">
            <label class="field">
              <span>服务名称</span>
              <input id="ss-name" type="text" value="${escapeHtml(s.site.server_name || '')}" maxlength="80" />
            </label>
            <label class="field">
              <span>对外访问基地址（Public Base URL）</span>
              <input id="ss-url" type="text" value="${escapeHtml(s.site.public_base_url || '')}" placeholder="如 https://sync.example.com（留空则按访问请求自动推导）" maxlength="300" />
            </label>
            <div class="card-foot">
              <button type="submit" class="btn btn-primary">保存</button>
            </div>
          </form>
        </div>
      `
      $('sync-site-form').onsubmit = async (e) => {
        e.preventDefault()
        try {
          await api('/api/admin/settings', {
            method: 'PATCH',
            body: JSON.stringify({
              site: {
                server_name: $('ss-name').value.trim(),
                public_base_url: $('ss-url').value.trim(),
              },
            }),
          })
          toast('已保存')
          await refreshAll()
        } catch (err) { toast(err.message) }
      }
      return
    }

    setCrumb('运行底座')
    pane.innerHTML = `
      <div class="detail-wrap">
        <section class="card">
          <div class="card-head">
            <h3>启动期基础设施（只读 · .env）</h3>
          </div>
          <div class="kv-grid">
            <div class="kv-item"><small>监听地址</small><strong>${escapeHtml(r.host)}:${r.port}</strong></div>
            <div class="kv-item"><small>数据库引擎</small><strong>${escapeHtml(r.db_engine.toUpperCase())}</strong></div>
            <div class="kv-item"><small>数据目录</small><strong>${escapeHtml(r.data_dir)}</strong></div>
            <div class="kv-item"><small>日志目录</small><strong>${escapeHtml(r.logs_dir || './logs')}</strong></div>
            <div class="kv-item" style="grid-column: 1 / -1;"><small>热配置文件</small><strong>${escapeHtml(r.settings_file)}</strong></div>
          </div>
        </section>
      </div>
    `
  }

  // --- 3 & 4. ASR / TTS 增强详情 ---
  function renderVoiceSectionDetail(pane, mode) {
    const isAsr = mode === 'asr'
    const key = state.selected[mode]
    const v = state.settings.voice
    const p = state.settings.providers

    if (key === 'policy') {
      setCrumb(isAsr ? '默认 ASR 策略' : '默认 TTS 策略')
      if (isAsr) {
        pane.innerHTML = `
          <div class="detail-wrap">
            <form id="asr-policy-form" class="card stack">
              <label class="field">
                <span>默认 ASR 语音识别模型（000 主通道）</span>
                <select id="ap-model"></select>
              </label>
              <label class="field">
                <span>自定义热词（每行一个）</span>
                <textarea id="ap-hotwords" rows="6" placeholder="每行输入一个专有名词">${escapeHtml((v.hotwords || []).join('\n'))}</textarea>
              </label>
              <div class="card-foot">
                <button type="submit" class="btn btn-primary">保存</button>
              </div>
            </form>
          </div>
        `
        fillSelect($('ap-model'), state.catalog.asr.options, v.default_asr_model, (x) => `${x.provider_name} · ${x.name}`)
        $('asr-policy-form').onsubmit = async (e) => {
          e.preventDefault()
          try {
            const hotwords = $('ap-hotwords').value.split('\n').map((s) => s.trim()).filter(Boolean)
            await api('/api/admin/settings', {
              method: 'PATCH',
              body: JSON.stringify({ voice: { default_asr_model: $('ap-model').value, hotwords } }),
            })
            toast('已保存')
            await refreshAll()
          } catch (err) { toast(err.message) }
        }
      } else {
        pane.innerHTML = `
          <div class="detail-wrap">
            <form id="tts-policy-form" class="card stack">
              <div class="two-col">
                <label class="field">
                  <span>默认 TTS 朗读音色（000 主通道）</span>
                  <select id="tp-voice"></select>
                </label>
                <label class="field">
                  <span>默认语速（0.5 ~ 2.0）</span>
                  <input id="tp-rate" type="number" step="0.05" min="0.5" max="2.0" value="${v.default_tts_rate ?? 1.0}" />
                </label>
              </div>
              <div class="card-foot">
                <button type="submit" class="btn btn-primary">保存</button>
              </div>
            </form>
          </div>
        `
        fillSelect($('tp-voice'), state.catalog.tts.options, v.default_tts_voice, (x) => `${x.provider_name} · ${x.name}`)
        $('tts-policy-form').onsubmit = async (e) => {
          e.preventDefault()
          try {
            await api('/api/admin/settings', {
              method: 'PATCH',
              body: JSON.stringify({
                voice: {
                  default_tts_voice: $('tp-voice').value,
                  default_tts_rate: Number($('tp-rate').value || 1.0),
                },
              }),
            })
            toast('已保存')
            await refreshAll()
          } catch (err) { toast(err.message) }
        }
      }
      return
    }

    const meta = PROVIDERS.find((x) => x.key === key) || PROVIDERS[0]
    const cfg = p[meta.key]
    setCrumb(meta.name)

    const catalogList = (isAsr ? state.catalog.asr.options : state.catalog.tts.options)
      .filter((x) => x.provider === meta.key)

    let fieldsHtml = ''
    if (meta.key === 'aliyun') {
      fieldsHtml = `
        <label class="field">
          <span>DashScope API Key</span>
          <input id="vp-aliyun-key" type="password" placeholder="${cfg.configured ? '已配置：' + escapeHtml(cfg.api_key_masked) + '（留空不变）' : '输入 API Key'}" />
        </label>
        ${isAsr ? `
          <div class="two-col">
            <label class="field">
              <span>ASR WebSocket 地址</span>
              <input id="vp-aliyun-ws" type="text" class="mono" value="${escapeHtml(cfg.asr_ws_url || '')}" />
            </label>
            <label class="field">
              <span>Vocabulary ID（可选）</span>
              <input id="vp-aliyun-vocab" type="text" class="mono" value="${escapeHtml(cfg.vocabulary_id || '')}" />
            </label>
          </div>
        ` : `<div class="callout">阿里云百炼 ASR 与 TTS 共用同一组 DashScope API Key。</div>`}
      `
    } else if (meta.key === 'volcengine') {
      fieldsHtml = `
        <div class="two-col">
          <label class="field">
            <span>API Key</span>
            <input id="vp-volc-key" type="password" placeholder="${cfg.api_key_masked ? '已配置：' + escapeHtml(cfg.api_key_masked) : '输入 API Key'}" />
          </label>
          <label class="field">
            <span>App ID（可选，2.0 鉴权）</span>
            <input id="vp-volc-appid" type="text" class="mono" value="${escapeHtml(cfg.app_id || '')}" />
          </label>
        </div>
        <label class="field">
          <span>Access Key（可选）</span>
          <input id="vp-volc-access" type="password" placeholder="${cfg.access_key_masked ? '已配置：' + escapeHtml(cfg.access_key_masked) : '输入 Access Key'}" />
        </label>
        ${isAsr ? `
          <label class="field">
            <span>ASR WebSocket 地址</span>
            <input id="vp-volc-asr-ws" type="text" class="mono" value="${escapeHtml(cfg.asr_ws_url || '')}" />
          </label>
        ` : `
          <div class="two-col">
            <label class="field">
              <span>TTS 接口地址</span>
              <input id="vp-volc-tts-url" type="text" class="mono" value="${escapeHtml(cfg.tts_url || '')}" />
            </label>
            <label class="field">
              <span>TTS V3 Base URL</span>
              <input id="vp-volc-tts-v3" type="text" class="mono" value="${escapeHtml(cfg.tts_v3_base_url || '')}" />
            </label>
          </div>
        `}
      `
    } else {
      fieldsHtml = `
        <label class="field">
          <span>MiniMax API Key</span>
          <input id="vp-mm-key" type="password" placeholder="${cfg.configured ? '已配置：' + escapeHtml(cfg.api_key_masked) + '（留空不变）' : '输入 API Key'}" />
        </label>
        ${isAsr ? `
          <label class="field">
            <span>ASR 接口地址</span>
            <input id="vp-mm-asr" type="text" class="mono" value="${escapeHtml(cfg.asr_url || '')}" />
          </label>
        ` : `
          <label class="field">
            <span>TTS 接口地址</span>
            <input id="vp-mm-tts" type="text" class="mono" value="${escapeHtml(cfg.tts_url || '')}" />
          </label>
        `}
      `
    }

    pane.innerHTML = `
      <div class="detail-wrap">
        <form id="vp-form" class="card stack">
          <div class="card-head" style="margin-bottom:0;">
            <div class="row-gap">
              <h3>${escapeHtml(meta.name)}</h3>
              <span class="badge ${cfg.configured ? 'badge-ok' : ''}">${cfg.configured ? '已配置' : '未配置'}</span>
            </div>
            <button type="button" class="btn btn-sm btn-danger-outline" id="vp-clear-key">清空 Key</button>
          </div>
          ${fieldsHtml}
          <div class="card-foot">
            <button type="submit" class="btn btn-primary">保存</button>
          </div>
        </form>

        <section class="card">
          <div class="card-head">
            <h3>内置${isAsr ? '模型' : '音色'}（${catalogList.length}）</h3>
          </div>
          <div class="tag-list">
            ${catalogList.map((x) => `<span class="model-tag">${escapeHtml(x.name)} <span class="muted mono">${escapeHtml(x.id)}</span></span>`).join('')}
          </div>
        </section>
      </div>
    `

    $('vp-clear-key').onclick = async () => {
      if (!confirm(`确认清空 ${meta.name} 已保存的密钥？`)) return
      const clearPatch = meta.key === 'volcengine'
        ? { clear_api_key: true, clear_access_key: true }
        : { clear_api_key: true }
      try {
        await api('/api/admin/settings', {
          method: 'PATCH',
          body: JSON.stringify({ providers: { [meta.key]: clearPatch } }),
        })
        toast('已清空')
        await refreshAll()
      } catch (err) { toast(err.message) }
    }

    $('vp-form').onsubmit = async (e) => {
      e.preventDefault()
      let payload = {}
      if (meta.key === 'aliyun') {
        payload = { api_key: $('vp-aliyun-key').value.trim() }
        if (isAsr) {
          payload.asr_ws_url = $('vp-aliyun-ws').value.trim()
          payload.vocabulary_id = $('vp-aliyun-vocab').value.trim()
        }
      } else if (meta.key === 'volcengine') {
        payload = {
          api_key: $('vp-volc-key').value.trim(),
          app_id: $('vp-volc-appid').value.trim(),
          access_key: $('vp-volc-access').value.trim(),
        }
        if (isAsr) payload.asr_ws_url = $('vp-volc-asr-ws').value.trim()
        else {
          payload.tts_url = $('vp-volc-tts-url').value.trim()
          payload.tts_v3_base_url = $('vp-volc-tts-v3').value.trim()
        }
      } else {
        payload = { api_key: $('vp-mm-key').value.trim() }
        if (isAsr) payload.asr_url = $('vp-mm-asr').value.trim()
        else payload.tts_url = $('vp-mm-tts').value.trim()
      }
      try {
        await api('/api/admin/settings', {
          method: 'PATCH',
          body: JSON.stringify({ providers: { [meta.key]: payload } }),
        })
        toast('已保存')
        await refreshAll()
      } catch (err) { toast(err.message) }
    }
  }

  // --- 5. 懒人模式（内置 MCP Server） ---
  function renderLazyMcpDetail(pane) {
    const mode = state.selected.lazy
    const data = state.mcpData
    if (!data) return
    const m = data.mcp
    const tools = data.tools || []

    if (mode === 'basic') {
      setCrumb('基本设置')
      const snip = state.mcpIncludeTokenInPrompt ? data.snippets.with_token : data.snippets.without_token
      pane.innerHTML = `
        <div class="detail-wrap">
          <section class="card stack">
            <div class="toggle-bar">
              <div>
                <strong>开启内置 MCP Server</strong>
                <div class="muted">关闭时 <code>/mcp</code> 拒绝一切访问；首次开启自动签发随机 Key</div>
              </div>
              <label class="switch-pill">
                <input type="checkbox" id="mcp-enable-toggle" ${m.enabled ? 'checked' : ''} />
                <span class="switch-slider"></span>
              </label>
            </div>

            <div class="flat-list">
              <div class="flat-row">
                <div class="cred-main">
                  <span class="cred-label">MCP Endpoint</span>
                  <div class="cred-val">${escapeHtml(data.endpoint)}</div>
                </div>
                <button type="button" class="btn btn-sm" id="mcp-copy-endpoint">复制</button>
              </div>
              <div class="flat-row">
                <div class="cred-main">
                  <span class="cred-label">当前 MCP Key</span>
                  <div class="cred-val">${m.has_token ? escapeHtml(m.token_preview) : '开启后自动生成'}</div>
                </div>
                <div class="row-gap">
                  <button type="button" class="btn btn-sm" id="mcp-copy-tok-quick" ${m.has_token ? '' : 'disabled'}>复制 Key</button>
                  <button type="button" class="btn btn-sm" id="mcp-goto-token">Key 管理</button>
                </div>
              </div>
            </div>
          </section>

          <section class="card stack">
            <div class="card-head" style="margin-bottom:0;">
              <h3>复制给你的 AI（自动挂载 CES MCP）</h3>
              <label class="check">
                <input type="checkbox" id="mcp-include-tok-chk" ${state.mcpIncludeTokenInPrompt ? 'checked' : ''} />
                包含真实 Key
              </label>
            </div>

            <textarea id="mcp-ai-prompt" class="prompt-box" readonly>${escapeHtml(snip.ai_prompt)}</textarea>

            <div class="card-foot">
              <button type="button" class="btn btn-sm" id="mcp-copy-json">仅复制 JSON</button>
              <button type="button" class="btn btn-primary" id="mcp-copy-prompt">一键复制给 AI</button>
            </div>
          </section>
        </div>
      `

      $('mcp-enable-toggle').onchange = async (e) => {
        const next = e.target.checked
        try {
          state.mcpData = await api('/api/admin/mcp', {
            method: 'PATCH',
            body: JSON.stringify({ enabled: next }),
          })
          toast(next ? 'MCP Server 已开启' : 'MCP Server 已关闭')
          renderSubnav()
          renderLazyMcpDetail(pane)
        } catch (err) {
          toast(err.message)
          e.target.checked = !next
        }
      }
      $('mcp-include-tok-chk').onchange = (e) => {
        state.mcpIncludeTokenInPrompt = e.target.checked
        renderLazyMcpDetail(pane)
      }
      $('mcp-copy-endpoint').onclick = () => copyText(data.endpoint, '已复制 Endpoint')
      $('mcp-copy-tok-quick').onclick = () => copyText(m.token || '', '已复制完整 Key')
      $('mcp-goto-token').onclick = () => switchSection('lazy', 'token')
      $('mcp-copy-json').onclick = () => copyText(snip.mcp_json, '已复制 JSON')
      $('mcp-copy-prompt').onclick = () => copyText(snip.ai_prompt, '已复制 AI 接入指令')
      return
    }

    if (mode === 'token') {
      setCrumb('Key管理')
      const statusBadge = !m.has_token
        ? '<span class="badge">未生成</span>'
        : (m.token_expired ? '<span class="badge badge-danger">已过期</span>' : '<span class="badge badge-ok">有效</span>')
      const curTtlVal = [0, 7, 30, 90, 365].includes(m.token_ttl_days) ? String(m.token_ttl_days) : 'custom'
      const localDtVal = m.token_expires_at ? m.token_expires_at.slice(0, 16) : ''
      const history = m.token_history || []

      pane.innerHTML = `
        <div class="detail-wrap">
          <section class="card">
            <div class="card-head">
              <div class="row-gap">
                <h3>当前 Key</h3>
                ${statusBadge}
              </div>
              <div class="row-gap">
                <button type="button" class="btn btn-sm" id="mcp-copy-full-tok" ${m.has_token ? '' : 'disabled'}>复制完整 Key</button>
                <button type="button" class="btn btn-sm btn-danger-outline" id="mcp-rotate-btn">重置随机 Key</button>
              </div>
            </div>
            <div class="kv-grid">
              <div class="kv-item"><small>Key 预览</small><strong>${escapeHtml(m.token_preview || '尚未生成')}</strong></div>
              <div class="kv-item"><small>签发时间（UTC）</small><strong>${escapeHtml(m.token_created_at || '-')}</strong></div>
              <div class="kv-item"><small>生效有效期</small><strong>${m.token_expires_at ? escapeHtml(m.token_expires_at) : '永不过期'}</strong></div>
              <div class="kv-item"><small>请求头</small><strong>Authorization: Bearer &lt;key&gt;</strong></div>
            </div>
          </section>

          <form id="mcp-ttl-form" class="card stack">
            <div class="card-head" style="margin-bottom:0;">
              <h3>生效时间</h3>
            </div>
            <div class="two-col">
              <label class="field">
                <span>有效期策略</span>
                <select id="mcp-ttl-preset">
                  <option value="0" ${curTtlVal === '0' ? 'selected' : ''}>永不过期</option>
                  <option value="7" ${curTtlVal === '7' ? 'selected' : ''}>7 天</option>
                  <option value="30" ${curTtlVal === '30' ? 'selected' : ''}>30 天</option>
                  <option value="90" ${curTtlVal === '90' ? 'selected' : ''}>90 天</option>
                  <option value="365" ${curTtlVal === '365' ? 'selected' : ''}>365 天</option>
                  <option value="custom" ${curTtlVal === 'custom' ? 'selected' : ''}>指定到期时间（UTC）</option>
                </select>
              </label>
              <label class="field ${curTtlVal === 'custom' ? '' : 'hidden'}" id="mcp-custom-exp-wrap">
                <span>到期时间（UTC）</span>
                <input id="mcp-custom-exp" type="datetime-local" value="${escapeHtml(localDtVal)}" />
              </label>
            </div>
            <div class="card-foot">
              <button type="submit" class="btn btn-primary">更新生效时间</button>
            </div>
          </form>

          <section class="card">
            <div class="card-head">
              <h3>历史 Key 列表（${history.length}）</h3>
              ${history.length ? '<button type="button" class="btn btn-sm btn-ghost" id="mcp-clear-history">清空</button>' : ''}
            </div>
            ${history.length ? `
              <table class="mig-table">
                <thead>
                  <tr><th>Key 预览</th><th>签发时间</th><th>失效时间</th><th class="num">状态</th></tr>
                </thead>
                <tbody>
                  ${history.map((h) => `
                    <tr>
                      <td class="mono">${escapeHtml(h.preview || '-')}</td>
                      <td class="mono muted">${escapeHtml(h.created_at || '-')}</td>
                      <td class="mono muted">${escapeHtml(h.revoked_at || '-')}</td>
                      <td class="num"><span class="badge">${escapeHtml(h.reason || '已失效')}</span></td>
                    </tr>
                  `).join('')}
                </tbody>
              </table>
            ` : '<p class="muted">暂无历史记录</p>'}
          </section>
        </div>
      `

      const presetEl = $('mcp-ttl-preset')
      presetEl.onchange = () => {
        $('mcp-custom-exp-wrap').classList.toggle('hidden', presetEl.value !== 'custom')
      }
      const buildTtlBody = () => {
        if (presetEl.value === 'custom') {
          const raw = $('mcp-custom-exp').value
          if (!raw) throw new Error('请选择具体的过期时间')
          return { token_expires_at: raw + ':00Z' }
        }
        return { token_ttl_days: Number(presetEl.value) }
      }

      $('mcp-copy-full-tok').onclick = () => copyText(m.token || '', '已复制完整 Key')
      $('mcp-rotate-btn').onclick = async () => {
        if (!confirm('确认重置 MCP Key？旧 Key 将立即失效并进入历史列表。')) return
        try {
          state.mcpData = await api('/api/admin/mcp/token/rotate', {
            method: 'POST',
            body: JSON.stringify(buildTtlBody()),
          })
          toast('Key 已重置')
          renderSubnav()
          renderLazyMcpDetail(pane)
        } catch (err) { toast(err.message) }
      }
      if ($('mcp-clear-history')) {
        $('mcp-clear-history').onclick = async () => {
          if (!confirm('确认清空历史 Key 记录？')) return
          try {
            state.mcpData = await api('/api/admin/mcp/token/history', { method: 'DELETE' })
            toast('已清空')
            renderLazyMcpDetail(pane)
          } catch (err) { toast(err.message) }
        }
      }
      $('mcp-ttl-form').onsubmit = async (e) => {
        e.preventDefault()
        try {
          state.mcpData = await api('/api/admin/mcp', {
            method: 'PATCH',
            body: JSON.stringify(buildTtlBody()),
          })
          toast('生效时间已更新')
          renderSubnav()
          renderLazyMcpDetail(pane)
        } catch (err) { toast(err.message) }
      }
      return
    }

    setCrumb('工具管理')
    const groups = {}
    for (const t of tools) {
      if (!groups[t.group]) groups[t.group] = []
      groups[t.group].push(t)
    }
    const accessBadge = (acc) => {
      if (acc === 'read') return '<span class="badge badge-ok">只读</span>'
      if (acc === 'danger') return '<span class="badge badge-danger">高危</span>'
      return '<span class="badge">写入</span>'
    }

    pane.innerHTML = `
      <div class="detail-wrap">
        <div class="detail-header">
          <span class="muted">勾选即实时开放给 AI，取消勾选立即收回</span>
          <div class="row-gap">
            <button type="button" class="btn btn-sm" id="mcp-preset-all">全选</button>
            <button type="button" class="btn btn-sm" id="mcp-preset-readonly">仅只读</button>
            <button type="button" class="btn btn-sm" id="mcp-preset-rec">恢复推荐</button>
          </div>
        </div>

        ${Object.entries(groups).map(([grpName, list]) => `
          <section class="card">
            <div class="card-head">
              <h3>${escapeHtml(grpName)}</h3>
              <span class="muted">${list.filter((x) => x.enabled).length} / ${list.length}</span>
            </div>
            <div class="flat-list">
              ${list.map((t) => `
                <label class="tool-item">
                  <input type="checkbox" data-mcp-tool="${escapeHtml(t.name)}" ${t.enabled ? 'checked' : ''} />
                  <div class="tool-body">
                    <div class="tool-head">
                      <strong>${escapeHtml(t.title)}</strong>
                      <span class="mono muted">${escapeHtml(t.name)}</span>
                      ${accessBadge(t.access)}
                    </div>
                    <div class="muted">${escapeHtml(t.description)}</div>
                  </div>
                </label>
              `).join('')}
            </div>
          </section>
        `).join('')}
      </div>
    `

    const saveEnabledTools = async (nextList, okMsg) => {
      try {
        state.mcpData = await api('/api/admin/mcp', {
          method: 'PATCH',
          body: JSON.stringify({ enabled_tools: nextList }),
        })
        toast(okMsg)
        renderSubnav()
        renderLazyMcpDetail(pane)
      } catch (err) { toast(err.message) }
    }

    pane.querySelectorAll('[data-mcp-tool]').forEach((cb) => {
      cb.onchange = () => {
        const checked = Array.from(pane.querySelectorAll('[data-mcp-tool]:checked')).map((el) => el.dataset.mcpTool)
        saveEnabledTools(checked, cb.checked ? `已开放 ${cb.dataset.mcpTool}` : `已关闭 ${cb.dataset.mcpTool}`)
      }
    })
    $('mcp-preset-all').onclick = () => saveEnabledTools(data.presets.all, '已开放全部工具')
    $('mcp-preset-readonly').onclick = () => saveEnabledTools(data.presets.readonly, '已切换为仅只读')
    $('mcp-preset-rec').onclick = () => saveEnabledTools(data.presets.recommended, '已恢复推荐清单')
  }

  // --- 6. 数据迁移详情（SQLite <-> MySQL & 本地 <-> 腾讯云 COS） ---
  async function renderMigrationDetail(pane) {
    const mode = state.selected.migration
    const isCosMode = mode === 'to_cos' || mode === 'from_cos'
    const toMysql = mode === 'to_mysql'
    const toCos = mode === 'to_cos'
    setCrumb(isCosMode ? (toCos ? '迁移至COS' : '从COS回迁') : (toMysql ? '迁移至MySQL' : '回迁至本地SQLite'))

    try {
      state.migrationStatus = await api('/api/admin/migration/status')
    } catch (err) {
      pane.innerHTML = `<div class="detail-wrap"><div class="card"><p class="error-text">${escapeHtml(err.message)}</p></div></div>`
      return
    }

    const st = state.migrationStatus

    if (isCosMode) {
      const ec = st.env_cos || {}
      const lo = st.local_objects || {}
      const cosTest = state.cosTestResult
      const cosRep = state.cosLastReport && state.cosLastReport.direction === (toCos ? 'local_to_cos' : 'cos_to_local')
        ? state.cosLastReport
        : null

      pane.innerHTML = `
        <div class="detail-wrap">
          <section class="card stack">
            <div class="card-head" style="margin-bottom:0;">
              <h3>附件存储状态</h3>
              <span class="badge">当前存储：${escapeHtml((st.storage_engine || 'local').toUpperCase())}</span>
            </div>
            <div class="kv-grid">
              <div class="kv-item"><small>本地附件目录（./data/objects）</small><strong>${lo.file_count || 0} 个文件 · ${formatBytes(lo.total_bytes || 0)}</strong></div>
              <div class="kv-item"><small>腾讯云 COS 开关（.env）</small><strong>${ec.enabled ? `已启用（${escapeHtml(ec.bucket || '-')}）` : '已关闭（默认存本地 ./data）'}</strong></div>
            </div>
            <div class="callout">${toCos
              ? '按原始 object_key 1:1 幂等上传至腾讯云 COS（已存在且大小一致的自动跳过）。'
              : '将腾讯云 COS 前缀下的全部附件完整下载回迁至本地 ./data/objects/ 目录，不删除云端文件。'}</div>
          </section>

          <form id="cos-mig-form" class="card stack">
            <div class="card-head" style="margin-bottom:0;">
              <h3>腾讯云 COS 连接信息</h3>
              <button type="button" class="btn btn-sm" id="cos-test-btn">测试 COS 连接</button>
            </div>

            <div class="two-col">
              <label class="field">
                <span>存储桶名称（COS_BUCKET）</span>
                <input id="cm-bucket" type="text" class="mono" value="${escapeHtml(ec.bucket || '')}" placeholder="如 my-bucket-1250000000" required />
              </label>
              <label class="field">
                <span>地域（COS_REGION）</span>
                <input id="cm-region" type="text" class="mono" value="${escapeHtml(ec.region || 'ap-shanghai')}" placeholder="如 ap-shanghai" required />
              </label>
            </div>

            <div class="two-col">
              <label class="field">
                <span>SecretId${ec.has_secret_id ? '（留空沿用 .env）' : ''}</span>
                <input id="cm-sid" type="password" placeholder="${ec.has_secret_id ? '留空自动沿用 .env 中 SecretId' : '输入腾讯云 SecretId'}" />
              </label>
              <label class="field">
                <span>SecretKey${ec.has_secret_key ? '（留空沿用 .env）' : ''}</span>
                <input id="cm-skey" type="password" placeholder="${ec.has_secret_key ? '留空自动沿用 .env 中 SecretKey' : '输入腾讯云 SecretKey'}" />
              </label>
            </div>

            <div class="two-col">
              <label class="field">
                <span>桶内目录前缀（COS_PREFIX）</span>
                <input id="cm-prefix" type="text" class="mono" value="${escapeHtml(ec.prefix || '/objects')}" placeholder="/objects" />
              </label>
              <label class="field">
                <span>自定义端点（可选，留空自动推导）</span>
                <input id="cm-endpoint" type="text" class="mono" value="${escapeHtml(ec.endpoint || '')}" placeholder="留空自动推导虚拟主机域名" />
              </label>
            </div>

            ${cosTest ? `
              <div class="callout">
                已连通 COS：<code>${escapeHtml(cosTest.base_url)}</code>（前缀 <code>${escapeHtml(cosTest.prefix || '/')}</code> 下已有 <strong>${cosTest.object_count}</strong> 个对象，共 ${formatBytes(cosTest.total_bytes)}）
              </div>
            ` : ''}

            <div class="switch-row">
              <label class="check"><input type="checkbox" id="cm-overwrite" /> 覆盖目标侧已存在的同名文件</label>
              <label class="check"><input type="checkbox" id="cm-update-env" /> 完成后同步更新 .env（重启服务生效）</label>
            </div>

            <div class="card-foot">
              <button type="submit" class="btn btn-primary" id="cos-run-btn">${toCos ? '开始迁移至 COS' : '开始从 COS 回迁至本地'}</button>
            </div>
          </form>

          ${cosRep ? `
            <section class="card stack">
              <div class="card-head" style="margin-bottom:0;">
                <div class="row-gap">
                  <h3>对象迁移报告</h3>
                  <span class="badge ${cosRep.failed ? 'badge-danger' : 'badge-ok'}">${toCos ? `上传 ${cosRep.uploaded}` : `下载 ${cosRep.downloaded}`} · 跳过 ${cosRep.skipped} · 失败 ${cosRep.failed} · ${cosRep.duration_ms} ms</span>
                </div>
                <button type="button" class="btn btn-sm" id="cos-copy-env">复制 .env 片段</button>
              </div>
              <div class="kv-grid">
                <div class="kv-item"><small>扫描文件总数</small><strong>${cosRep.total_files} 个</strong></div>
                <div class="kv-item"><small>累计体积</small><strong>${formatBytes(cosRep.total_bytes)}</strong></div>
              </div>
              ${(cosRep.errors || []).length ? `<div class="callout callout-danger">${cosRep.errors.map(escapeHtml).join('<br>')}</div>` : ''}
              <div class="code-block"><pre style="margin:0;">${escapeHtml(cosRep.env_snippet)}</pre></div>
            </section>
          ` : ''}
        </div>
      `

      const collectCos = () => ({
        bucket: $('cm-bucket').value.trim(),
        region: $('cm-region').value.trim() || 'ap-shanghai',
        secret_id: $('cm-sid').value.trim(),
        secret_key: $('cm-skey').value.trim(),
        prefix: $('cm-prefix').value.trim(),
        endpoint: $('cm-endpoint').value.trim(),
        fallback_env_credentials: true,
        overwrite_existing: Boolean($('cm-overwrite')?.checked),
        auto_update_env: Boolean($('cm-update-env')?.checked),
      })

      $('cos-test-btn').onclick = async () => {
        const btn = $('cos-test-btn')
        btn.disabled = true
        btn.textContent = '连接中...'
        try {
          state.cosTestResult = await api('/api/admin/migration/test-cos', {
            method: 'POST',
            body: JSON.stringify(collectCos()),
          })
          toast('COS 连接成功')
          await renderMigrationDetail(pane)
        } catch (err) { toast(err.message) }
        finally { btn.disabled = false; btn.textContent = '测试 COS 连接' }
      }

      $('cos-mig-form').onsubmit = async (e) => {
        e.preventDefault()
        if (!confirm(toCos ? '确认将本地 ./data/objects 附件迁入腾讯云 COS？' : '确认从腾讯云 COS 回迁附件至本地 ./data/objects？')) return
        const runBtn = $('cos-run-btn')
        runBtn.disabled = true
        runBtn.textContent = '迁移中...'
        try {
          const ep = toCos ? '/api/admin/migration/to-cos' : '/api/admin/migration/from-cos'
          state.cosLastReport = await api(ep, { method: 'POST', body: JSON.stringify(collectCos()) })
          toast(state.cosLastReport.failed ? '部分文件失败，请查看报告' : 'COS 迁移完成')
          await renderMigrationDetail(pane)
        } catch (err) { toast(err.message) }
        finally {
          runBtn.disabled = false
          runBtn.textContent = toCos ? '开始迁移至 COS' : '开始从 COS 回迁至本地'
        }
      }

      if ($('cos-copy-env') && cosRep) {
        $('cos-copy-env').onclick = () => copyText(cosRep.env_snippet, '已复制 .env 片段')
      }
      return
    }

    const em = st.env_mysql || {}
    const report = state.migrationLastReport && state.migrationLastReport.direction === (toMysql ? 'sqlite_to_mysql' : 'mysql_to_sqlite')
      ? state.migrationLastReport
      : null
    const testRes = state.migrationTestResult

    pane.innerHTML = `
      <div class="detail-wrap">
        <section class="card stack">
          <div class="card-head" style="margin-bottom:0;">
            <h3>数据源状态</h3>
            <span class="badge">当前引擎：${escapeHtml(st.active_engine.toUpperCase())}</span>
          </div>
          <div class="kv-grid">
            <div class="kv-item"><small>当前活跃库总行数</small><strong>${st.active_total_rows} 行</strong></div>
            <div class="kv-item"><small>本地 SQLite（data.db）</small><strong>${st.sqlite.exists ? `${formatBytes(st.sqlite.size_bytes)} · ${st.sqlite.total_rows} 行` : '未生成'}</strong></div>
          </div>
          <div class="callout">附件文件固定存放在本地 <code>./data/objects/</code>，跨机迁移时顺手拷贝该目录即可。</div>
        </section>

        <form id="mig-form" class="card stack">
          <div class="card-head" style="margin-bottom:0;">
            <h3>${toMysql ? '目标 MySQL 连接' : '源 MySQL 连接'}</h3>
            <button type="button" class="btn btn-sm" id="mig-test-btn">测试连接</button>
          </div>

          <div class="two-col">
            <label class="field">
              <span>主机地址</span>
              <input id="mig-host" type="text" class="mono" value="${escapeHtml(em.host || '127.0.0.1')}" required />
            </label>
            <label class="field">
              <span>端口</span>
              <input id="mig-port" type="number" min="1" max="65535" class="mono" value="${em.port || 3306}" required />
            </label>
          </div>

          <div class="three-col">
            <label class="field">
              <span>用户名</span>
              <input id="mig-user" type="text" class="mono" value="${escapeHtml(em.user || 'root')}" required />
            </label>
            <label class="field">
              <span>密码${em.has_password ? '（留空沿用 .env）' : ''}</span>
              <input id="mig-password" type="password" placeholder="${em.has_password ? '留空沿用 .env 密码' : '输入密码'}" />
            </label>
            <label class="field">
              <span>数据库名</span>
              <input id="mig-database" type="text" class="mono" value="${escapeHtml(em.database || 'chat_enhance_server')}" required />
            </label>
          </div>

          ${testRes ? `
            <div class="callout">
              已连通 MySQL ${escapeHtml(testRes.mysql_version || '')} · <code>${escapeHtml(testRes.host)}:${testRes.port}/${escapeHtml(testRes.database)}</code>（已有 ${testRes.total_rows} 行）
            </div>
          ` : ''}

          <div class="switch-row">
            ${toMysql ? `
              <label class="check"><input type="checkbox" id="mig-overwrite" /> 允许清空并覆盖目标库已有数据</label>
            ` : `
              <label class="check"><input type="checkbox" id="mig-backup" checked /> 回迁前自动备份原 data.db</label>
            `}
            <label class="check"><input type="checkbox" id="mig-update-env" /> 完成后同步更新 .env（重启生效）</label>
          </div>

          <div class="card-foot">
            <button type="submit" class="btn btn-primary" id="mig-run-btn">${toMysql ? '开始迁移至 MySQL' : '开始回迁至本地 SQLite'}</button>
          </div>
        </form>

        ${report ? `
          <section class="card stack">
            <div class="card-head" style="margin-bottom:0;">
              <div class="row-gap">
                <h3>迁移报告</h3>
                <span class="badge badge-ok">已核对 ${report.total_rows} 行 · ${report.duration_ms} ms</span>
              </div>
              <button type="button" class="btn btn-sm" id="mig-copy-env">复制 .env 片段</button>
            </div>
            ${report.backup_path ? `<div class="callout">原本地库已备份至：<code>${escapeHtml(report.backup_path)}</code></div>` : ''}
            <div class="code-block"><pre style="margin:0;">${escapeHtml(report.env_snippet)}</pre></div>
            <table class="mig-table">
              <thead><tr><th>数据表</th><th class="num">已迁移行数</th></tr></thead>
              <tbody>
                ${Object.entries(report.table_counts || {}).map(([t, n]) => `<tr><td class="mono">${escapeHtml(t)}</td><td class="num">${n}</td></tr>`).join('')}
              </tbody>
            </table>
          </section>
        ` : ''}

        ${!toMysql && (st.backups || []).length ? `
          <section class="card">
            <div class="card-head">
              <h3>本地库备份（data/backups/）</h3>
            </div>
            <div class="flat-list">
              ${st.backups.map((b) => `
                <div class="flat-row">
                  <span class="mono">${escapeHtml(b.name)}</span>
                  <span class="muted mono">${formatBytes(b.size_bytes)}</span>
                </div>
              `).join('')}
            </div>
          </section>
        ` : ''}
      </div>
    `

    const collectPayload = () => ({
      host: $('mig-host').value.trim(),
      port: Number($('mig-port').value || 3306),
      user: $('mig-user').value.trim(),
      password: $('mig-password').value,
      database: $('mig-database').value.trim(),
      fallback_env_password: Boolean(em.has_password),
      overwrite_target: toMysql ? Boolean($('mig-overwrite')?.checked) : false,
      backup_existing_sqlite: toMysql ? true : Boolean($('mig-backup')?.checked),
      auto_update_env: Boolean($('mig-update-env')?.checked),
    })

    $('mig-test-btn').onclick = async () => {
      const btn = $('mig-test-btn')
      btn.disabled = true
      btn.textContent = '连接中...'
      try {
        state.migrationTestResult = await api('/api/admin/migration/test-mysql', {
          method: 'POST',
          body: JSON.stringify(collectPayload()),
        })
        toast('MySQL 连接成功')
        await renderMigrationDetail(pane)
      } catch (err) { toast(err.message) }
      finally { btn.disabled = false; btn.textContent = '测试连接' }
    }

    $('mig-form').onsubmit = async (e) => {
      e.preventDefault()
      if (!confirm(toMysql ? '确认全量迁移本地 SQLite 到目标 MySQL？' : '确认从 MySQL 全量回迁至本地 SQLite？')) return
      const runBtn = $('mig-run-btn')
      runBtn.disabled = true
      runBtn.textContent = '迁移中...'
      try {
        const endpoint = toMysql ? '/api/admin/migration/to-mysql' : '/api/admin/migration/to-sqlite'
        state.migrationLastReport = await api(endpoint, {
          method: 'POST',
          body: JSON.stringify(collectPayload()),
        })
        toast('迁移完成')
        await renderMigrationDetail(pane)
      } catch (err) { toast(err.message) }
      finally {
        runBtn.disabled = false
        runBtn.textContent = toMysql ? '开始迁移至 MySQL' : '开始回迁至本地 SQLite'
      }
    }

    if ($('mig-copy-env') && report) {
      $('mig-copy-env').onclick = () => copyText(report.env_snippet, '已复制 .env 片段')
    }
  }

  // --- 7. MFA 绑定详情 ---
  function renderSecurityDetail(pane) {
    const key = state.selected.security
    const a = state.settings.auth

    if (key === 'mfa') {
      setCrumb('TOTP 动态验证')
      const policy = a.mfa_policy || 'every_login'
      pane.innerHTML = `
        <div class="detail-wrap">
          ${!a.mfa_enabled ? `
            <section class="card stack">
              <div class="card-head" style="margin-bottom:0;">
                <div class="row-gap">
                  <h3>TOTP 二次验证</h3>
                  <span class="badge">未开启</span>
                </div>
                <button type="button" id="mfa-start-btn" class="btn btn-primary btn-sm">${state.mfaSecret ? '重新生成密钥' : '生成绑定密钥'}</button>
              </div>
              <p class="muted">兼容 Apple 密码、1Password、Google / Microsoft Authenticator。</p>

              <div id="mfa-setup-panel" class="stack ${state.mfaSecret ? '' : 'hidden'}">
                <div class="mfa-setup-grid">
                  <div class="qr-box">
                    ${state.mfaQrDataUri ? `<img src="${state.mfaQrDataUri}" alt="TOTP 二维码" />` : ''}
                    <span class="muted">手机扫码直接添加</span>
                  </div>
                  <div class="stack">
                    <div class="field">
                      <span>手动输入密钥（Base32）</span>
                      <div class="code-block">${escapeHtml(state.mfaSecret)}</div>
                    </div>
                    <div class="row-gap">
                      <button type="button" id="mfa-copy-secret" class="btn btn-sm">复制密钥</button>
                      <button type="button" id="mfa-copy-uri" class="btn btn-sm">复制 otpauth URI</button>
                    </div>
                    <label class="field">
                      <span>输入 6 位动态码激活</span>
                      <div class="input-with-btn">
                        <input id="mfa-verify-enable-code" type="text" placeholder="6 位数字" class="mono" />
                        <button type="button" class="btn btn-sm" id="mfa-paste-enable">粘贴</button>
                      </div>
                    </label>
                    <div class="card-foot" style="margin-top:4px;">
                      <button type="button" id="mfa-confirm-enable-btn" class="btn btn-primary">验证并开启</button>
                    </div>
                  </div>
                </div>
              </div>
            </section>
          ` : `
            <section class="card stack">
              <div class="card-head" style="margin-bottom:0;">
                <div class="row-gap">
                  <h3>TOTP 二次验证</h3>
                  <span class="badge badge-ok">已开启</span>
                  <span class="muted">剩余恢复码 ${a.recovery_codes_remaining} 个</span>
                </div>
                <div class="row-gap">
                  <button type="button" id="mfa-open-reset-btn" class="btn btn-sm">重置并重新绑定</button>
                  <button type="button" id="mfa-open-disable-btn" class="btn btn-sm btn-danger-outline">关闭 MFA</button>
                </div>
              </div>

              <div class="field">
                <span>登录验证频率</span>
                <div class="policy-options">
                  <label class="policy-opt ${policy === 'every_login' ? 'active' : ''}">
                    <input type="radio" name="mfa-policy" value="every_login" ${policy === 'every_login' ? 'checked' : ''} />
                    <div>
                      <strong>每次登录都需要</strong>
                      <div class="muted">安全性最高，每次输入密码后均校验 6 位动态码</div>
                    </div>
                  </label>
                  <label class="policy-opt ${policy === 'daily_first' ? 'active' : ''}">
                    <input type="radio" name="mfa-policy" value="daily_first" ${policy === 'daily_first' ? 'checked' : ''} />
                    <div>
                      <strong>每天第一次登录需要</strong>
                      <div class="muted">当前浏览器当日通过一次后，当天退出重登免重复验证</div>
                    </div>
                  </label>
                </div>
              </div>
            </section>
          `}

          ${state.mfaRecoveryCodes.length ? `
            <section class="card stack">
              <div class="callout callout-danger">请保存以下一次性恢复码（仅展示本次，丢失设备时可用于登录或关闭 MFA）：</div>
              <div class="code-block code-block-rel">
                <button type="button" id="mfa-copy-recovery-top" class="code-copy-float">复制</button>
                <pre style="margin:0;">${escapeHtml(state.mfaRecoveryCodes.join('\n'))}</pre>
              </div>
              <div class="card-foot">
                <button type="button" id="mfa-download-recovery" class="btn btn-sm">下载为 TXT 文件</button>
                <button type="button" id="mfa-copy-recovery" class="btn btn-sm btn-primary">复制全部恢复码</button>
              </div>
            </section>
          ` : ''}
        </div>
      `

      if ($('mfa-start-btn')) {
        $('mfa-start-btn').onclick = async () => {
          try {
            const res = await api('/api/admin/auth/mfa/setup', { method: 'POST' })
            state.mfaSecret = res.secret
            state.mfaUri = res.otpauth_uri
            state.mfaQrDataUri = res.qr_svg_data_uri || ''
            renderSecurityDetail(pane)
          } catch (err) { toast(err.message) }
        }
      }
      if ($('mfa-copy-secret')) $('mfa-copy-secret').onclick = () => copyText(state.mfaSecret, '已复制密钥')
      if ($('mfa-copy-uri')) $('mfa-copy-uri').onclick = () => copyText(state.mfaUri, '已复制 URI')
      if ($('mfa-paste-enable')) $('mfa-paste-enable').onclick = () => pasteInto($('mfa-verify-enable-code'))
      if ($('mfa-copy-recovery')) $('mfa-copy-recovery').onclick = () => copyText(state.mfaRecoveryCodes.join('\n'), '已复制全部恢复码')
      if ($('mfa-copy-recovery-top')) $('mfa-copy-recovery-top').onclick = () => copyText(state.mfaRecoveryCodes.join('\n'), '已复制全部恢复码')
      if ($('mfa-download-recovery')) {
        $('mfa-download-recovery').onclick = () => {
          const siteName = state.settings?.site?.server_name || 'Chat Enhance Server'
          const txt = [
            `${siteName} - MFA 一次性恢复码`,
            `导出时间: ${new Date().toISOString()}`,
            '请离线妥善保管，每个恢复码仅可使用一次：',
            '',
            ...state.mfaRecoveryCodes,
            '',
          ].join('\n')
          downloadTextFile('chat-enhance-server-mfa-recovery-codes.txt', txt)
          toast('已下载恢复码 TXT 文件')
        }
      }
      if ($('mfa-confirm-enable-btn')) {
        $('mfa-confirm-enable-btn').onclick = async () => {
          try {
            const res = await api('/api/admin/auth/mfa/enable', {
              method: 'POST',
              body: JSON.stringify({ code: $('mfa-verify-enable-code').value.trim() }),
            })
            state.mfaSecret = ''
            state.mfaUri = ''
            state.mfaQrDataUri = ''
            state.mfaRecoveryCodes = res.recovery_codes || []
            toast('MFA 已开启')
            await refreshAll()
          } catch (err) { toast(err.message) }
        }
      }
      pane.querySelectorAll('input[name="mfa-policy"]').forEach((radio) => {
        radio.onchange = async () => {
          try {
            await api('/api/admin/auth/mfa/policy', {
              method: 'PATCH',
              body: JSON.stringify({ mfa_policy: radio.value }),
            })
            toast(radio.value === 'daily_first' ? '已切换为：每天第一次登录需要' : '已切换为：每次登录都需要')
            await refreshAll()
          } catch (err) { toast(err.message) }
        }
      })
      if ($('mfa-open-reset-btn')) $('mfa-open-reset-btn').onclick = () => openMfaActionModal('reset')
      if ($('mfa-open-disable-btn')) $('mfa-open-disable-btn').onclick = () => openMfaActionModal('disable')
      return
    }

    if (key === 'password') {
      setCrumb('管理员密码')
      pane.innerHTML = `
        <div class="detail-wrap">
          <form id="sec-password-form" class="card stack">
            <div class="card-head" style="margin-bottom:0;">
              <h3>修改管理员密码（admin）</h3>
              <span class="badge ${a.is_default_password ? 'badge-danger' : 'badge-ok'}">${a.is_default_password ? '默认密码' : '已自定义'}</span>
            </div>
            <label class="field">
              <span>当前密码</span>
              <input id="sp-current" type="password" autocomplete="current-password" required />
            </label>
            <label class="field">
              <span>新密码（至少 6 位）</span>
              <input id="sp-new" type="password" minlength="6" autocomplete="new-password" required />
            </label>
            <div class="card-foot">
              <button type="submit" class="btn btn-primary">更新密码</button>
            </div>
          </form>
        </div>
      `
      $('sec-password-form').onsubmit = async (e) => {
        e.preventDefault()
        try {
          await api('/api/admin/auth/password', {
            method: 'POST',
            body: JSON.stringify({
              current_password: $('sp-current').value,
              new_password: $('sp-new').value,
            }),
          })
          toast('密码已更新')
          await refreshAll()
        } catch (err) { toast(err.message) }
      }
      return
    }

    setCrumb('安全概览')
    pane.innerHTML = `
      <div class="detail-wrap">
        <section class="card">
          <div class="kv-grid">
            <div class="kv-item"><small>管理员账号</small><strong>${escapeHtml(a.username)}</strong></div>
            <div class="kv-item"><small>密码状态</small><strong>${a.is_default_password ? '默认密码' : '已自定义'}</strong></div>
            <div class="kv-item"><small>MFA 状态</small><strong>${a.mfa_enabled ? '已启用' : '未启用'}</strong></div>
            <div class="kv-item"><small>剩余恢复码</small><strong>${a.recovery_codes_remaining} 个</strong></div>
          </div>
        </section>
      </div>
    `
  }

  // ---------------- MFA Disable / Reset Modal ----------------

  function setMfaActionMode(mode) {
    state.mfaActionMode = mode
    document.querySelectorAll('#mfa-mode-tabs .seg-tab').forEach((btn) => {
      btn.classList.toggle('active', btn.dataset.mfaMode === mode)
    })
    $('mfa-mode-normal').classList.toggle('hidden', mode !== 'normal')
    $('mfa-mode-force').classList.toggle('hidden', mode !== 'force')
  }

  function openMfaActionModal(actionType) {
    state.mfaActionType = actionType
    const isReset = actionType === 'reset'
    $('mfa-action-title').textContent = isReset ? '重置 MFA 并重新绑定' : '关闭 MFA 二次验证'
    $('mfa-action-desc').textContent = isReset
      ? '验证通过后将作废旧 MFA，并立即生成全新的二维码供扫码重绑。'
      : '验证通过后将关闭二次验证；如设备与恢复码均已丢失，请切至右侧粘贴 APP_SECRET 强制关闭。'
    $('mfa-action-submit').textContent = isReset ? '确认重置并生成新二维码' : '确认关闭 MFA'
    $('ma-pwd').value = ''
    $('ma-code').value = ''
    $('ma-app-secret').value = ''
    setMfaActionMode('normal')
    $('mfa-action-modal').classList.remove('hidden')
  }

  function closeMfaActionModal() {
    $('mfa-action-modal').classList.add('hidden')
  }

  document.querySelectorAll('#mfa-mode-tabs .seg-tab').forEach((btn) => {
    btn.onclick = () => setMfaActionMode(btn.dataset.mfaMode)
  })
  $('mfa-action-close').onclick = closeMfaActionModal
  $('mfa-action-cancel').onclick = closeMfaActionModal
  $('ma-paste-code').onclick = () => pasteInto($('ma-code'))
  $('ma-paste-secret').onclick = () => pasteInto($('ma-app-secret'))

  $('mfa-action-form').onsubmit = async (e) => {
    e.preventDefault()
    const payload = state.mfaActionMode === 'force'
      ? { app_secret: $('ma-app-secret').value.trim() }
      : { password: $('ma-pwd').value, code: $('ma-code').value.trim() }
    if (state.mfaActionMode === 'force' && !payload.app_secret) {
      toast('请粘贴服务器 .env 中的 APP_SECRET')
      return
    }
    try {
      if (state.mfaActionType === 'reset') {
        const res = await api('/api/admin/auth/mfa/reset', {
          method: 'POST',
          body: JSON.stringify(payload),
        })
        closeMfaActionModal()
        state.mfaRecoveryCodes = []
        state.mfaSecret = res.secret
        state.mfaUri = res.otpauth_uri
        state.mfaQrDataUri = res.qr_svg_data_uri || ''
        toast('旧 MFA 已重置，请扫描新二维码重新绑定')
        await refreshAll()
      } else {
        await api('/api/admin/auth/mfa/disable', {
          method: 'POST',
          body: JSON.stringify(payload),
        })
        closeMfaActionModal()
        state.mfaRecoveryCodes = []
        toast('MFA 已关闭')
        await refreshAll()
      }
    } catch (err) { toast(err.message) }
  }

  $('step-up-close').onclick = () => closeStepUp(true)
  $('step-up-cancel').onclick = () => closeStepUp(true)
  $('su-paste-code').onclick = () => pasteInto($('su-code'))

  $('step-up-form').onsubmit = async (e) => {
    e.preventDefault()
    $('step-up-err').classList.add('hidden')
    const btn = $('step-up-submit')
    btn.disabled = true
    try {
      const resp = await fetch(_stepUpSubmitPath || '/api/admin/auth/step-up', {
        method: 'POST',
        credentials: 'same-origin',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
          password: $('su-pwd').value,
          code: $('su-code').value.trim(),
        }),
      })
      const data = await resp.json().catch(() => ({}))
      if (!resp.ok) {
        const msg = data?.detail?.error?.message || data?.detail || `HTTP ${resp.status}`
        $('step-up-err').textContent = typeof msg === 'string' ? msg : JSON.stringify(msg)
        $('step-up-err').classList.remove('hidden')
        return
      }
      const r = _stepUpResolver
      _stepUpResolver = null
      $('step-up-modal').classList.add('hidden')
      if (r) r.resolve(true)
    } finally {
      btn.disabled = false
    }
  }

  // ---------------- Create Channel Modal ----------------

  function openCreateChannelModal() {
    $('channel-modal').classList.remove('hidden')
    const defaultAsr = state.settings.voice.default_asr_model
    const defaultTts = state.settings.voice.default_tts_voice
    $('new-ch-id').value = ''
    $('new-ch-alias').value = ''
    $('new-ch-name').value = ''
    $('new-ch-note').value = ''
    $('new-ch-sync').checked = true
    $('new-ch-asr').checked = true
    $('new-ch-tts').checked = true
    $('new-ch-max-devices').value = state.settings.channels.default_max_devices
    $('new-ch-daily-asr').value = state.settings.channels.default_daily_asr_limit
    $('new-ch-daily-tts').value = state.settings.channels.default_daily_tts_limit
    fillSelect($('new-ch-asr-model'), state.catalog.asr.options, defaultAsr, (x) => `${x.provider_name} · ${x.name}`)
    fillSelect($('new-ch-tts-voice'), state.catalog.tts.options, defaultTts, (x) => `${x.provider_name} · ${x.name}`)
    renderWhitelistChecks($('new-ch-asr-allowed'), state.catalog.asr.options, [defaultAsr], 3)
    renderWhitelistChecks($('new-ch-tts-allowed'), state.catalog.tts.options, [defaultTts], 3)
  }

  function closeCreateChannelModal() {
    $('channel-modal').classList.add('hidden')
  }

  // ---------------- Global Event Bindings ----------------

  document.querySelectorAll('.rail-item').forEach((btn) => {
    btn.onclick = () => switchSection(btn.dataset.section)
  })

  $('default-pwd-pill').onclick = () => switchSection('security', 'password')
  $('subnav-action-btn').onclick = openCreateChannelModal
  $('modal-close').onclick = closeCreateChannelModal
  $('modal-cancel').onclick = closeCreateChannelModal
  $('refresh-btn').onclick = () => refreshAll().then(() => toast('已刷新'))

  $('logout-btn').onclick = async () => {
    await api('/api/admin/auth/logout', { method: 'POST' })
    await boot()
  }

  $('channel-create-form').onsubmit = async (e) => {
    e.preventDefault()
    const chosenAsr = $('new-ch-asr-model').value
    const chosenTts = $('new-ch-tts-voice').value
    const asrAllowed = getCheckedValues($('new-ch-asr-allowed'))
    const ttsAllowed = getCheckedValues($('new-ch-tts-allowed'))
    if (!asrAllowed.includes(chosenAsr)) asrAllowed.unshift(chosenAsr)
    if (!ttsAllowed.includes(chosenTts)) ttsAllowed.unshift(chosenTts)

    const payload = {
      alias: $('new-ch-alias').value.trim() || null,
      name: $('new-ch-name').value.trim(),
      note: $('new-ch-note').value.trim(),
      sync_enabled: $('new-ch-sync').checked,
      asr_enabled: $('new-ch-asr').checked,
      tts_enabled: $('new-ch-tts').checked,
      max_devices: Number($('new-ch-max-devices').value || 0),
      daily_asr_limit: Number($('new-ch-daily-asr').value || 0),
      daily_tts_limit: Number($('new-ch-daily-tts').value || 0),
      asr_model: chosenAsr,
      asr_allowed_models: asrAllowed.slice(0, 3),
      tts_voice: chosenTts,
      tts_allowed_voices: ttsAllowed.slice(0, 3),
    }
    const cid = $('new-ch-id').value.trim()
    if (cid) payload.channel_id = cid

    try {
      const res = await api('/api/admin/channels', { method: 'POST', body: JSON.stringify(payload) })
      closeCreateChannelModal()
      state.selected.channels = res.item?.channel_id || state.selected.channels
      toast('已创建')
      switchSection('channels', state.selected.channels)
      await refreshAll()
    } catch (err) { toast(err.message) }
  }

  $('login-form').onsubmit = async (e) => {
    e.preventDefault()
    $('login-error').classList.add('hidden')
    try {
      const res = await api('/api/admin/auth/login', {
        method: 'POST',
        body: JSON.stringify({
          username: $('login-username').value.trim(),
          password: $('login-password').value,
        }),
      })
      if (res.mfa_required) {
        state.challengeToken = res.challenge_token
        $('login-form').classList.add('hidden')
        $('mfa-form').classList.remove('hidden')
        $('mfa-code').focus()
        return
      }
      await boot()
    } catch (err) {
      $('login-error').textContent = err.message
      $('login-error').classList.remove('hidden')
    }
  }

  $('mfa-form').onsubmit = async (e) => {
    e.preventDefault()
    $('login-error').classList.add('hidden')
    try {
      await api('/api/admin/auth/mfa/verify', {
        method: 'POST',
        body: JSON.stringify({
          challenge_token: state.challengeToken,
          code: $('mfa-code').value.trim(),
        }),
      })
      $('mfa-form').classList.add('hidden')
      $('login-form').classList.remove('hidden')
      $('mfa-code').value = ''
      await boot()
    } catch (err) {
      $('login-error').textContent = err.message
      $('login-error').classList.remove('hidden')
    }
  }

  $('mfa-back-btn').onclick = () => {
    $('mfa-form').classList.add('hidden')
    $('login-form').classList.remove('hidden')
  }

  window.addEventListener('hashchange', () => {
    restoreFromHash()
    if (state.settings) {
      renderChrome()
      renderSubnav()
      renderDetail()
    }
  })

  boot().catch((err) => toast(err.message))
})()
