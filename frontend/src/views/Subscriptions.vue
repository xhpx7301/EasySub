<template>
  <div>
    <div class="head">
      <h1>{{ t('nav.subscriptions') }}</h1>
      <button class="btn" @click="openNew">+ {{ t('sub.add') }}</button>
    </div>

    <div class="bar">
      <div class="seg">
        <button :class="{ on: filter === '' }" @click="setFilter('')">{{ t('sub.filterAll') }}</button>
        <button :class="{ on: filter === 'recurring' }" @click="setFilter('recurring')">{{ t('sub.filterRecurring') }}</button>
        <button :class="{ on: filter === 'one_time' }" @click="setFilter('one_time')">{{ t('sub.filterOneTime') }}</button>
      </div>
      <input v-model="search" class="search-box" :placeholder="'🔍 ' + t('sub.searchPh')" />
      <div class="bar-acts">
        <button type="button" class="btn ghost sm mode-btn" :class="{ active: manage === 'sort' }"
                :aria-pressed="manage === 'sort'" @click="setManage('sort')">
          <span class="btn-ico" v-html="icon('grip')"></span>{{ t('sub.sortMode') }}
        </button>
        <button type="button" class="btn ghost sm mode-btn" :class="{ active: manage === 'select' }"
                :aria-pressed="manage === 'select'" @click="setManage('select')">
          <span class="btn-ico" v-html="icon('check')"></span>{{ t('sub.selectMode') }}
        </button>
        <button type="button" class="btn ghost sm" @click="exportCsv">⬇️ CSV</button>
        <label class="btn ghost sm" style="margin:0;cursor:pointer">⬆️ CSV
          <input type="file" accept=".csv,text/csv" hidden @change="importCsv" />
        </label>
      </div>
      <span v-if="!manage" class="muted drag-hint">⠿ {{ t('sub.dragHint') }}</span>
    </div>

    <div v-if="listErr" class="card err" role="alert" style="display:flex;align-items:center;justify-content:space-between;gap:12px">
      <span>{{ listErr }}</span>
      <button type="button" class="btn ghost sm" @click="load">{{ t('sub.retry') }}</button>
    </div>
    <div v-else-if="!subs.length" class="card muted">{{ t('dashboard.none') }}</div>

    <!-- 按分类分组 -->
    <div v-for="(g, gi) in grouped" :key="g.key" class="cat-group"
         :class="{ 'drop-cat': dragOverCat === g.key }"
         :draggable="manage !== 'select'"
         @dragstart="onCatDragStart(g.key, $event)"
         @dragover.prevent="onCatDragOver(g.key)"
         @dragend="clearDrag"
         @drop="onCatDrop(g.key)">
      <div class="cat-head">
        <span class="grip" v-if="manage !== 'select'">⠿</span>
        <span class="cat-ico">{{ g.icon }}</span>
        <span class="cat-name">{{ g.name }}</span>
        <span class="cat-count">{{ g.items.length }}</span>
        <div v-if="manage === 'sort'" class="cat-sort">
          <button type="button" class="icon-btn sm-btn" :disabled="gi === 0"
                  :aria-label="t('sub.moveCatUp', { name: g.name })" :title="t('sub.moveCatUp', { name: g.name })"
                  @click="moveCat(g.key, -1)"><span v-html="icon('chevronU')"></span></button>
          <button type="button" class="icon-btn sm-btn" :disabled="gi === grouped.length - 1"
                  :aria-label="t('sub.moveCatDown', { name: g.name })" :title="t('sub.moveCatDown', { name: g.name })"
                  @click="moveCat(g.key, 1)"><span v-html="icon('chevronD')"></span></button>
        </div>
        <button v-else-if="manage === 'select'" type="button" class="btn ghost sm cat-sel-btn" @click="toggleCat(g)">
          {{ g.items.every((s) => selected.has(s.id)) ? t('sub.selectNone') : t('sub.selectAll') }}
        </button>
      </div>

      <div class="sub-grid">
        <div v-for="(s, si) in g.items" :key="s.id" class="card sub-card"
             :class="{
               inactive: !s.is_active,
               expired: isExpired(s),
               soon: isSoon(s),
               'drop-card': dragOverSub === s.id,
               selecting: manage === 'select',
               picked: manage === 'select' && selected.has(s.id)
             }"
             :draggable="manage !== 'select'"
             @click="manage === 'select' && toggleSel(s.id)"
             @dragstart.stop="onCardDragStart(g.key, s.id, $event)"
             @dragover.prevent.stop="onCardDragOver(g.key, s.id)"
             @dragend="clearDrag"
             @drop.stop="onCardDrop(g.key, s.id)">
          <div class="sc-head">
            <input v-if="manage === 'select'" type="checkbox" class="sc-check"
                   :checked="selected.has(s.id)" :aria-label="s.name"
                   @click.stop @change="toggleSel(s.id)" />
            <img v-if="isImg(s.icon)" :src="s.icon" loading="lazy" decoding="async" class="sc-ico" />
            <span v-else class="sc-ico emoji">{{ s.icon || '🔖' }}</span>
            <div class="sc-title">
              <div class="sc-name">{{ s.name }}</div>
              <div class="muted sc-plan" v-if="s.plan">{{ s.plan }}</div>
            </div>
            <span class="tag" :class="s.billing_type">
              {{ s.billing_type === 'recurring' ? t('sub.recurring') : t('sub.oneTime') }}
            </span>
          </div>

          <div class="sc-amount">
            {{ s.amount.toFixed(2) }} <span class="muted cur">{{ s.currency }}</span>
            <span v-if="s.billing_type === 'recurring'" class="muted cycle">/ {{ cycleText(s) }}</span>
          </div>

          <div v-if="isExpired(s)" class="expired-banner">⚠️ {{ t('sub.expiredTag') }}</div>
          <div v-else-if="isSoon(s)" class="soon-banner">⏰ {{ t('sub.soonTag') }}</div>

          <div v-if="s.remark" class="sc-remark">📝 {{ s.remark }}</div>

          <div class="sc-rows">
            <div v-if="s.next_renewal_date" class="sc-row">
              <span class="muted">📅 {{ t('sub.nextRenewal') }}</span>
              <span class="due" :class="dueClass(s)">{{ s.next_renewal_date }} · {{ dueText(s) }}</span>
            </div>
            <div class="sc-row" v-if="s.ipv4">
              <span class="muted">🌐 IPv4</span><span class="mono">{{ s.ipv4 }}</span>
            </div>
            <div class="sc-row" v-if="s.ipv6">
              <span class="muted">🌐 IPv6</span><span class="mono">{{ s.ipv6 }}</span>
            </div>
            <div class="sc-row" v-if="payName(s)">
              <span class="muted">💳 {{ t('sub.payment') }}</span><span>{{ payName(s) }}</span>
            </div>
            <div class="sc-row" v-if="s.billing_type === 'recurring'">
              <span class="muted">🔁 {{ t('sub.autoRenew') }}</span>
              <span>{{ s.auto_renew ? '✓' : '✗' }}</span>
            </div>
            <div class="sc-row" v-if="s.family_members && s.family_members.length">
              <span class="muted">👨‍👩‍👧 {{ t('sub.family') }}</span>
              <span>{{ s.family_members.join('、') }}</span>
            </div>
          </div>

          <div v-if="manage === 'sort'" class="sc-acts">
            <button type="button" class="btn sm ghost sort-act" :disabled="si === 0"
                    @click.stop="moveSub(g.key, s.id, -1)">
              <span class="btn-ico" v-html="icon('chevronU')"></span>{{ t('sub.moveUp') }}
            </button>
            <button type="button" class="btn sm ghost sort-act" :disabled="si === g.items.length - 1"
                    @click.stop="moveSub(g.key, s.id, 1)">
              <span class="btn-ico" v-html="icon('chevronD')"></span>{{ t('sub.moveDown') }}
            </button>
          </div>
          <div v-else-if="manage !== 'select'" class="sc-acts">
            <button class="btn sm ghost" @click="openEdit(s)">{{ t('sub.edit') }}</button>
            <button v-if="s.billing_type === 'recurring'" class="btn sm" @click="askRenew(s)">♻️ {{ t('sub.renew') }}</button>
            <button class="btn sm danger" @click="askDelete(s)">{{ t('sub.delete') }}</button>
          </div>
        </div>
      </div>
    </div>

    <!-- 批量操作底部浮动栏 -->
    <div v-if="manage === 'select'" class="bulk-bar" role="toolbar" :aria-label="t('sub.selectMode')">
      <span class="bulk-n" role="status">{{ t('sub.selectedN', { n: selected.size }) }}</span>
      <button type="button" class="btn sm ghost" :disabled="!visibleIds.length || bulkBusy" @click="toggleAllVisible">
        {{ allVisibleSelected ? t('sub.selectNone') : t('sub.selectAll') }}
      </button>
      <span class="bulk-sep"></span>
      <button type="button" class="btn sm" :disabled="!selectedRecurring.length || bulkBusy" @click="askBulkRenew">
        ♻️ {{ t('sub.renew') }}
      </button>
      <button type="button" class="btn sm ghost" :disabled="!selected.size || bulkBusy" @click="bulkSetActive(true)">
        {{ t('sub.enable') }}
      </button>
      <button type="button" class="btn sm ghost" :disabled="!selected.size || bulkBusy" @click="bulkSetActive(false)">
        {{ t('sub.disable') }}
      </button>
      <select class="bulk-cat" :disabled="!selected.size || bulkBusy" :aria-label="t('sub.moveToCat')"
              :value="''" @change="bulkSetCategory($event)">
        <option value="" disabled>{{ t('sub.moveToCat') }}</option>
        <option :value="NONE">{{ t('sub.uncategorized') }}</option>
        <option v-for="c in categories" :key="c.id" :value="String(c.id)">{{ c.icon }} {{ c.name }}</option>
      </select>
      <button type="button" class="btn sm danger" :disabled="!selected.size || bulkBusy" @click="askBulkDelete">
        {{ t('sub.delete') }}
      </button>
      <button type="button" class="btn sm ghost" @click="setManage('select')">{{ t('sub.done') }}</button>
    </div>

    <!-- 续费确认弹窗（支持单个与批量） -->
    <BaseModal v-if="renewTarget || renewBulk" style="width:460px" @close="closeRenew">
      <template #default="{ titleId }">
        <h3 :id="titleId">♻️ {{ t('sub.renewTitle') }}</h3>
        <p style="font-size:14px;line-height:1.6">
          {{ renewBulk ? t('sub.bulkRenewMsg', { n: selectedRecurring.length }) : t('sub.renewMsg', { name: renewTarget.name }) }}
        </p>
        <label class="opt" :class="{ on: renewMode === 'due' }">
          <input type="radio" value="due" v-model="renewMode" />
          <div>
            <div>{{ t('sub.renewDue') }}</div>
            <div v-if="!renewBulk" class="muted opt-d">→ {{ previewDue }}</div>
          </div>
        </label>
        <label class="opt" :class="{ on: renewMode === 'today' }">
          <input type="radio" value="today" v-model="renewMode" />
          <div>
            <div>{{ t('sub.renewToday') }}</div>
            <div v-if="!renewBulk" class="muted opt-d">→ {{ previewToday }}</div>
          </div>
        </label>
        <div class="row" style="justify-content:flex-end;margin-top:16px">
          <button type="button" class="btn ghost" @click="closeRenew">{{ t('sub.cancel') }}</button>
          <button type="button" class="btn" :disabled="renewing" @click="confirmRenew">{{ t('sub.confirm') }}</button>
        </div>
      </template>
    </BaseModal>

    <!-- 删除确认（需验证密码；支持单个与批量） -->
    <BaseModal v-if="delTarget || delBulk" style="width:420px" @close="closeDelete">
      <template #default="{ titleId }">
        <h3 :id="titleId">🗑️ {{ t('sub.deleteTitle') }}</h3>
        <p style="font-size:14px;line-height:1.6">
          {{ delBulk ? t('sub.bulkDeleteTip', { n: selected.size }) : t('sub.deletePwdTip', { name: delTarget.name }) }}
        </p>
        <input v-model="delPwd" type="password" :placeholder="t('sub.pwdPh')" @keyup.enter="confirmDelete" />
        <p v-if="delErr" class="err" role="alert">{{ delErr }}</p>
        <div class="row" style="justify-content:flex-end;margin-top:16px">
          <button type="button" class="btn ghost" @click="closeDelete">{{ t('sub.cancel') }}</button>
          <button type="button" class="btn danger" :disabled="deleting || !delPwd" @click="confirmDelete">{{ t('sub.delete') }}</button>
        </div>
      </template>
    </BaseModal>

    <!-- 添加/编辑订阅 -->
    <BaseModal v-if="showForm" class="sub-form-modal" @close="showForm = false">
      <template #default="{ titleId }">
        <div class="modal-head">
          <h3 :id="titleId">{{ form.id ? t('sub.edit') : t('sub.add') }}</h3>
          <button type="button" class="icon-btn" :aria-label="t('common.close')" @click="showForm = false">✕</button>
        </div>

        <div class="modal-body">
          <div class="block">
            <div class="block-t">{{ t('sub.secService') }}</div>
            <div class="svc-top">
              <div class="icon-pick">
                <img v-if="isImg(form.icon)" :src="form.icon" class="ico-lg" />
                <span v-else class="ico-lg emoji">{{ form.icon || '🔖' }}</span>
              </div>
              <div class="svc-name-wrap">
                <label>{{ t('sub.name') }}</label>
                <input v-model="form.name" @input="onNameInput" @keydown.esc="onNameEsc" autocomplete="off" />
                <div v-if="suggestions.length" class="suggest">
                  <div v-for="s in suggestions" :key="s.slug" class="suggest-i" @click="pickService(s)">
                    <img :src="s.icon" class="ico" /> {{ s.name }}
                  </div>
                </div>
              </div>
              <div class="svc-plan-wrap">
                <label>{{ t('sub.plan') }}</label>
                <input v-model="form.plan" :placeholder="t('sub.planPh')" />
              </div>
            </div>
            <label>{{ t('sub.remark') }}</label>
            <input v-model="form.remark" :placeholder="t('sub.remarkPh')" />

            <!-- VPS：IP 地址（选填） -->
            <template v-if="isVpsCategory">
              <label>{{ t('sub.ipLabel') }}</label>
              <div class="form-2col">
                <div>
                  <input v-model="form.ipv4" :placeholder="t('sub.ipv4')" />
                </div>
                <div>
                  <input v-model="form.ipv6" :placeholder="t('sub.ipv6')" />
                </div>
              </div>
            </template>

            <button type="button" class="btn ghost sm" style="margin-top:8px" @click="openBrowser">📚 {{ t('sub.browse') }}</button>

            <details class="icon-lib" @toggle="onIconDetailsToggle">
              <summary>{{ t('sub.icon') }} — {{ t('sub.iconLibrary') }} / URL / {{ t('sub.uploadIcon') }}</summary>
              <input v-model="form.icon" placeholder="🔖 emoji / /static/... / https://..." style="margin:8px 0" />
              <div class="row icon-url-row" style="margin-bottom:8px">
                <input v-model="iconUrl" :placeholder="t('sub.iconUrl')" style="flex:1;min-width:140px" />
                <button type="button" class="btn ghost sm" @click="importIconUrl">{{ t('sub.iconUrlImport') }}</button>
                <label class="btn ghost sm" style="width:auto;margin:0;cursor:pointer">{{ t('sub.uploadIcon') }}
                  <input type="file" accept="image/*" hidden @change="uploadIcon" />
                </label>
              </div>
              <input v-model="iconSearch" class="icon-search" :placeholder="t('sub.iconSearchPh')" type="search" />
              <div v-if="iconLibLoading" class="muted icon-empty">{{ t('common.loading') }}</div>
              <div v-else-if="iconLibErr" class="muted icon-empty">
                {{ iconLibErr }}
                <button type="button" class="btn ghost sm" style="margin-left:8px" @click="ensureIconLibrary(true)">{{ t('sub.retry') }}</button>
              </div>
              <template v-else>
                <div class="lib-grid">
                  <img v-for="it in filteredIconLib" :key="it.slug" :src="it.icon" :title="`${it.name} · ${it.domain}`"
                       loading="lazy" decoding="async" class="lib-ico" @click="form.icon = it.icon" />
                </div>
                <div v-if="!filteredIconLib.length" class="muted icon-empty">{{ t('sub.iconSearchEmpty') }}</div>
              </template>
            </details>
          </div>

          <div class="block">
            <div class="block-t">{{ t('sub.secPrice') }}</div>
            <div class="form-2col">
              <div>
                <label>{{ t('sub.amount') }}</label>
                <input v-model.number="form.amount" type="number" step="0.01" inputmode="decimal" />
              </div>
              <div>
                <label>{{ t('sub.currency') }}</label>
                <select v-model="form.currency">
                  <option v-for="c in currencies" :key="c.code" :value="c.code">{{ c.code }} {{ c.symbol }}</option>
                </select>
              </div>
            </div>
          </div>

          <div class="block">
            <div class="block-t">{{ t('sub.secBilling') }}</div>
            <div class="form-3col">
              <div>
                <label>{{ t('sub.billingType') }}</label>
                <select v-model="form.billing_type">
                  <option value="recurring">{{ t('sub.recurring') }}</option>
                  <option value="one_time">{{ t('sub.oneTime') }}</option>
                </select>
              </div>
              <template v-if="form.billing_type === 'recurring'">
                <div>
                  <label>{{ t('sub.cycleCount') }}</label>
                  <input v-model.number="form.cycle_count" type="number" min="1" inputmode="numeric" />
                </div>
                <div>
                  <label>{{ t('sub.cycle') }}</label>
                  <select v-model="form.cycle">
                    <option value="day">{{ t('sub.day') }}</option>
                    <option value="week">{{ t('sub.week') }}</option>
                    <option value="month">{{ t('sub.month') }}</option>
                    <option value="year">{{ t('sub.year') }}</option>
                  </select>
                </div>
              </template>
            </div>
            <div class="form-2col">
              <div>
                <label>{{ t('sub.startDate') }}</label>
                <input v-model="form.start_date" type="date" />
              </div>
              <div v-if="form.billing_type === 'recurring'">
                <div class="field-title" style="margin:10px 0 4px">
                  <label>{{ t('sub.nextRenewal') }}</label>
                  <button class="icon-btn sm-btn" type="button" :title="t('sub.calcNextTip')" @click="recomputeNext">
                    <span v-html="icon('calendar')"></span>
                  </button>
                </div>
                <input v-model="form.next_renewal_date" type="date" />
              </div>
            </div>
            <div class="row" v-if="form.billing_type === 'recurring'" style="margin-top:10px">
              <div class="reminder-rules">
                <div class="rules-head">
                  <div>
                    <div class="field-title"><label>{{ t('sub.reminderRules') }}</label></div>
                    <div class="muted rules-hint">{{ t('sub.reminderRulesHint') }}</div>
                  </div>
                  <div class="rules-actions">
                    <button class="btn ghost sm" type="button" @click="applyReminderPreset">{{ t('sub.applyPreset') }}</button>
                    <button class="icon-btn" type="button" :title="t('sub.addRule')" @click="addReminderRule">
                      <span v-html="icon('plus')"></span>
                    </button>
                  </div>
                </div>
                <div v-for="(rule, index) in form.reminder_rules" :key="rule.id" class="rule-row">
                  <label class="rule-enabled"><input v-model="rule.enabled" type="checkbox" /> {{ t('sub.enabled') }}</label>
                  <select v-model="rule.timing" @change="normalizeRule(rule)">
                    <option value="before">{{ t('sub.beforeDue') }}</option>
                    <option value="due">{{ t('sub.onDue') }}</option>
                    <option value="after" :disabled="form.auto_renew">{{ t('sub.afterDue') }}</option>
                  </select>
                  <input v-model.number="rule.value" type="number" min="1" inputmode="numeric" :disabled="rule.timing === 'due'" @change="normalizeRule(rule)" />
                  <select v-model="rule.unit" :disabled="rule.timing === 'due'" @change="normalizeRule(rule)">
                    <option value="day">{{ t('sub.days') }}</option>
                    <option value="hour">{{ t('sub.hours') }}</option>
                  </select>
                  <button class="icon-btn danger-icon" type="button" :title="t('sub.removeRule')" @click="removeReminderRule(index)">
                    <span v-html="icon('trash')"></span>
                  </button>
                </div>
                <div v-if="form.auto_renew && form.reminder_rules.some((rule) => rule.timing === 'after')" class="muted rules-hint">{{ t('sub.afterAutoHint') }}</div>
              </div>
            </div>
            <div class="form-2col" v-if="form.billing_type === 'recurring'">
              <div>
                <label>{{ t('sub.active') }}</label>
                <select v-model="form.is_active"><option :value="true">✓</option><option :value="false">✗</option></select>
              </div>
              <div>
                <label>{{ t('sub.autoRenew') }} <span class="auto-tip" :title="t('sub.autoRenewTip')">?</span></label>
                <select v-model="form.auto_renew"><option :value="true">✓</option><option :value="false">✗</option></select>
              </div>
            </div>
          </div>

          <div class="block" v-if="form.billing_type === 'recurring'">
            <div class="block-t">{{ t('sub.secTrialCard') }}</div>
            <div class="form-2col">
              <div><label>{{ t('sub.trialEnd') }}</label><input type="date" v-model="form.trial_end" /></div>
              <div><label>{{ t('sub.cancelBy') }}</label><input type="date" v-model="form.cancel_by" /></div>
            </div>
            <div class="form-2col">
              <div><label>{{ t('sub.cardLast4') }}</label><input v-model="form.card_last4" maxlength="4" inputmode="numeric" placeholder="4242" /></div>
              <div><label>{{ t('sub.cardExpiry') }}</label><input v-model="form.card_expiry" placeholder="MM/YY" /></div>
            </div>
          </div>

          <div class="block">
            <div class="block-t">{{ t('sub.secClassify') }}</div>
            <div class="form-2col">
              <div>
                <label>{{ t('sub.category') }}</label>
                <select v-model="form.category_id">
                  <option :value="null">—</option>
                  <option v-for="c in categories" :key="c.id" :value="c.id">{{ c.icon }} {{ c.name }}</option>
                </select>
              </div>
              <div>
                <label>{{ t('sub.payment') }}</label>
                <select v-model="form.payment_method_id">
                  <option :value="null">—</option>
                  <option v-for="p in methods" :key="p.id" :value="p.id">{{ p.icon }} {{ p.name }}</option>
                </select>
              </div>
            </div>
          </div>

          <div class="block">
            <div class="block-t">{{ t('sub.secFamily') }}</div>
            <div class="chips" v-if="form.family_members.length">
              <span v-for="(m, i) in form.family_members" :key="i" class="chip">
                {{ m }} <a href="#" @click.prevent="form.family_members.splice(i, 1)">✕</a>
              </span>
            </div>
            <div class="row" style="align-items:center">
              <input v-model="newMember" :placeholder="t('sub.familyPh')" @keyup.enter="addMember" style="flex:1;min-width:0" />
              <button type="button" class="btn ghost sm" @click="addMember">{{ t('sub.familyAdd') }}</button>
            </div>
          </div>

          <div class="block">
            <div class="block-t">{{ t('sub.secBundle') }}</div>
            <div class="row radio-row">
              <label class="rb"><input type="radio" value="none" v-model="bundleMode" /> {{ t('sub.bundleNone') }}</label>
              <label class="rb"><input type="radio" value="join" v-model="bundleMode" /> {{ t('sub.bundleJoin') }}</label>
              <label class="rb"><input type="radio" value="create" v-model="bundleMode" /> {{ t('sub.bundleCreate') }}</label>
            </div>
            <select v-if="bundleMode === 'join'" v-model="form.bundle_id" style="margin-top:8px">
              <option :value="null">—</option>
              <option v-for="b in bundles" :key="b.id" :value="b.id">{{ b.name }}</option>
            </select>
            <input v-if="bundleMode === 'create'" v-model="newBundleName" :placeholder="t('sub.bundleName')" style="margin-top:8px" />
          </div>

          <div class="block">
            <div class="block-t">{{ t('sub.secExtra') }}</div>
            <label>{{ t('sub.website') }}</label>
            <input v-model="form.url" type="url" placeholder="https://..." />
            <label>{{ t('sub.notes') }}</label>
            <textarea v-model="form.notes" rows="2"></textarea>
          </div>

          <div class="block">
            <div class="block-t">{{ t('sub.secCalendar') }}</div>
            <label class="rb"><input type="checkbox" v-model="form.show_in_calendar" /> {{ t('sub.showInCalendar') }}</label>
          </div>
        </div>

        <div class="modal-foot">
          <p v-if="formErr" class="err" role="alert" style="margin:0 0 8px">{{ formErr }}</p>
          <div class="modal-foot-btns">
            <button type="button" class="btn ghost" @click="showForm = false">{{ t('sub.cancel') }}</button>
            <button type="button" class="btn" :disabled="saving" @click="save">{{ t('sub.save') }}</button>
          </div>
        </div>
      </template>
    </BaseModal>

    <!-- 按分类浏览服务库 -->
    <BaseModal v-if="showBrowser" mask-class="browser" class="sub-form-modal" @close="showBrowser = false">
      <template #default="{ titleId }">
        <div class="modal-head">
          <h3 :id="titleId">📚 {{ t('sub.browseTitle') }}</h3>
          <button type="button" class="btn ghost sm" @click="showBrowser = false">{{ t('common.close') }}</button>
        </div>
        <div class="browser-search">
          <p class="muted">{{ t('sub.pickHint') }}</p>
          <input v-model="browserQ" :aria-label="t('sub.serviceSearch')" :placeholder="t('sub.serviceSearch')" type="search" />
          <div v-if="browserGroups.length > 1" class="browser-categories">
            <button type="button" class="category-arrow previous" :aria-label="t('sub.previousCategories')"
                    :disabled="!browserCategoryScroll.previous" @click="scrollBrowserCategories(-1)">
              <span class="btn-ico" v-html="icon('chevron')"></span>
            </button>
            <div ref="browserCategoryStrip" class="category-strip" role="group" :aria-label="t('sub.category')"
                 @scroll.passive="updateBrowserCategoryScroll">
              <button type="button" class="category-filter" :aria-pressed="!browserCategory" @click="browserCategory = ''">
                {{ t('sub.filterAll') }}
              </button>
              <button v-for="group in browserGroups" :key="group.key" type="button" class="category-filter"
                      :aria-pressed="browserCategory === group.key" @click="browserCategory = group.key">
                {{ group.label }}
              </button>
            </div>
            <button type="button" class="category-arrow" :aria-label="t('sub.nextCategories')"
                    :disabled="!browserCategoryScroll.next" @click="scrollBrowserCategories(1)">
              <span class="btn-ico" v-html="icon('chevron')"></span>
            </button>
          </div>
        </div>
        <div ref="browserResults" class="modal-body">
          <div v-if="iconLibLoading" class="muted" role="status">{{ t('common.loading') }}</div>
          <div v-else-if="iconLibErr" class="muted" role="alert">
            {{ iconLibErr }}
            <button type="button" class="btn ghost sm" style="margin-left:8px" @click="ensureIconLibrary(true)">{{ t('sub.retry') }}</button>
          </div>
          <template v-else>
            <div v-for="g in groupedLib" :key="g.key" class="lib-group">
              <div v-if="!browserCategory" class="lib-group-t">{{ g.label }}</div>
              <div class="svc-grid">
                <button v-for="s in g.items" :key="s.slug" type="button" class="svc" :title="s.name" @click="pickFromBrowser(s)">
                  <img :src="s.icon" alt="" loading="lazy" decoding="async" class="svc-ico" /> <span>{{ s.name }}</span>
                </button>
              </div>
            </div>
            <p v-if="!groupedLib.length" class="muted" role="status">{{ t('sub.serviceSearchEmpty') }}</p>
          </template>
        </div>
      </template>
    </BaseModal>

    <div class="toast-wrap">
      <div v-for="tst in toasts" :key="tst.id" class="toast" :class="tst.type">{{ tst.msg }}</div>
    </div>
  </div>
</template>

<script setup>
import { computed, nextTick, onMounted, reactive, ref, watch } from 'vue'
import { useI18n } from 'vue-i18n'
import { useRoute, useRouter } from 'vue-router'
import api from '../api'
import { useAuth } from '../stores/auth'
import { icon } from '../icons'
import BaseModal from '../components/BaseModal.vue'

const { t, te } = useI18n()
const auth = useAuth()
const route = useRoute()
const router = useRouter()
const subs = ref([])
const currencies = ref([])
const categories = ref([])
const methods = ref([])
const bundles = ref([])
const iconLib = ref([])
const iconLibLoaded = ref(false)
const iconLibLoading = ref(false)
const iconLibErr = ref('')
const listErr = ref('')
let loadSeq = 0
let iconLibPromise = null
const filter = ref('')
const showForm = ref(false)
const formErr = ref('')
const form = ref({})
const newMember = ref('')
const iconUrl = ref('')
const iconSearch = ref('')
const bundleMode = ref('none')
const newBundleName = ref('')
const suggestions = ref([])

const showBrowser = ref(false)
const browserQ = ref('')
const browserCategory = ref('')
const browserResults = ref(null)
const browserCategoryStrip = ref(null)
const browserCategoryScroll = reactive({ previous: false, next: false })

const renewTarget = ref(null)
const renewBulk = ref(false)
const renewMode = ref('due')
const renewing = ref(false)

const delTarget = ref(null)
const delBulk = ref(false)
const delPwd = ref('')
const delErr = ref('')
const deleting = ref(false)

const saving = ref(false)
const manage = ref('') // '' | 'sort' | 'select'
const selected = reactive(new Set())
const bulkBusy = ref(false)

const toasts = ref([])
let toastId = 0
function toast(msg, type = 'ok') {
  const id = ++toastId
  toasts.value.push({ id, msg, type })
  setTimeout(() => { toasts.value = toasts.value.filter((x) => x.id !== id) }, 2600)
}

function isImg(v) { return typeof v === 'string' && (v.startsWith('/') || v.startsWith('http')) }
function payName(s) {
  const p = methods.value.find((x) => x.id === s.payment_method_id)
  return p ? `${p.icon || ''} ${p.name}`.trim() : ''
}
function cycleText(s) {
  const n = s.cycle_count > 1 ? s.cycle_count + ' ' : ''
  return n + t('sub.' + s.cycle)
}
function daysLeft(s) {
  if (!s.next_renewal_date) return null
  return Math.ceil((new Date(s.next_renewal_date) - new Date()) / 86400000)
}
function dueText(s) {
  const d = daysLeft(s)
  if (d === null) return ''
  if (d < 0) return t('sub.expiredTag')
  return d === 0 ? t('dashboard.today') : t('dashboard.daysLeft', { n: d })
}
function dueClass(s) {
  const d = daysLeft(s)
  if (d === null) return ''
  if (d < 0) return 'overdue'
  if (d <= 7) return 'soon'
  return ''
}
function isExpired(s) {
  if (s.billing_type !== 'recurring' || !s.next_renewal_date) return false
  return daysLeft(s) < 0
}
function isSoon(s) {
  if (s.billing_type !== 'recurring' || !s.next_renewal_date) return false
  const d = daysLeft(s)
  return d >= 0 && d <= 7
}

/* ---------- 客户端续费日计算（与后端 billing.add_cycle 锚定日算法对齐） ---------- */
function parseLocalDate(v) {
  if (v instanceof Date) return new Date(v.getFullYear(), v.getMonth(), v.getDate())
  const m = String(v || '').match(/^(\d{4})-(\d{2})-(\d{2})/)
  if (m) return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]))
  const d = new Date(v)
  return new Date(d.getFullYear(), d.getMonth(), d.getDate())
}
function addMonths(d, months, anchorDay = null) {
  const base = parseLocalDate(d)
  const day = anchorDay || base.getDate()
  const target = new Date(base.getFullYear(), base.getMonth() + months, 1)
  const dim = new Date(target.getFullYear(), target.getMonth() + 1, 0).getDate()
  target.setDate(Math.min(day, dim))
  return target
}
function addCycle(dateStr, cycle, count, anchorDay = null) {
  const n = Math.max(1, count || 1)
  const d = parseLocalDate(dateStr)
  if (cycle === 'day') { d.setDate(d.getDate() + n); return d }
  if (cycle === 'week') { d.setDate(d.getDate() + n * 7); return d }
  if (cycle === 'year') return addMonths(d, n * 12, anchorDay)
  return addMonths(d, n, anchorDay)
}
function toISO(d) {
  const x = parseLocalDate(d)
  return `${x.getFullYear()}-${String(x.getMonth() + 1).padStart(2, '0')}-${String(x.getDate()).padStart(2, '0')}`
}
function ruleId() {
  return globalThis.crypto?.randomUUID?.() || `rule-${Date.now()}-${Math.random().toString(16).slice(2)}`
}
function newReminderRule(timing = 'before', value = 1, unit = 'day') {
  return { id: ruleId(), enabled: true, timing, value, unit }
}
function defaultReminderRules() {
  return [
    newReminderRule('before', 7),
    newReminderRule('before', 3),
    newReminderRule('before', 1),
    newReminderRule('due', 0, 'day')
  ]
}
function normalizeRule(rule) {
  if (rule.timing === 'due') {
    rule.value = 0
    rule.unit = 'day'
    return
  }
  rule.value = Math.max(1, Number(rule.value) || 1)
  if (!['day', 'hour'].includes(rule.unit)) rule.unit = 'day'
}
function normalizeReminderRules(rules, legacy) {
  if (Array.isArray(rules)) {
    return rules.map((item) => {
      const rule = {
        id: item?.id || ruleId(),
        enabled: item?.enabled !== false,
        timing: ['before', 'due', 'after'].includes(item?.timing) ? item.timing : 'before',
        value: item?.value,
        unit: item?.unit || 'day'
      }
      normalizeRule(rule)
      return rule
    })
  }
  const days = String(legacy || '').split(',')
    .map((value) => Number(value.trim()))
    .filter((value) => Number.isInteger(value) && value >= 0)
  return days.map((value) => value === 0
    ? newReminderRule('due', 0, 'day')
    : newReminderRule('before', value, 'day'))
}
function addReminderRule() { form.value.reminder_rules.push(newReminderRule()) }
function removeReminderRule(index) { form.value.reminder_rules.splice(index, 1) }
function applyReminderPreset() { form.value.reminder_rules = defaultReminderRules() }
function legacyReminderDays(rules) {
  return rules
    .filter((rule) => rule.enabled && rule.unit === 'day' && ['before', 'due'].includes(rule.timing))
    .map((rule) => rule.timing === 'due' ? 0 : rule.value)
    .filter((value, index, all) => all.indexOf(value) === index)
    .sort((a, b) => b - a)
    .join(',')
}

function blank() {
  return {
    id: null, name: '', plan: '', icon: '', amount: 0, currency: 'CNY',
    category_id: null, payment_method_id: null, bundle_id: null, billing_type: 'recurring',
    cycle: 'month', cycle_count: 1, start_date: new Date().toISOString().slice(0, 10),
    next_renewal_date: '', end_date: null, url: '', notes: '', remark: '', ipv4: '', ipv6: '',
    remind_days_before: '7,3,1,0', reminder_rules: defaultReminderRules(), auto_renew: true, is_active: true,
    show_in_calendar: true, family_members: [],
    trial_end: null, cancel_by: null, card_last4: '', card_expiry: ''
  }
}

let suppressAuto = false
function recomputeNext() {
  if (form.value.billing_type !== 'recurring') { form.value.next_renewal_date = ''; return }
  if (form.value.start_date) {
    form.value.next_renewal_date = toISO(addCycle(form.value.start_date, form.value.cycle, form.value.cycle_count))
  }
}
watch(
  () => [form.value.start_date, form.value.cycle, form.value.cycle_count, form.value.billing_type],
  () => { if (!suppressAuto && showForm.value) recomputeNext() }
)

/* ---------- 分组与拖拽排序 ---------- */
// orderMap: { catKey: [subId, ...] } ; catOrder: [catKey, ...]
const orderMap = reactive({})
const catOrder = ref([])
const NONE = 'none'

function catKeyOf(s) { return s.category_id == null ? NONE : String(s.category_id) }
function catMeta(key) {
  if (key === NONE) return { icon: '🗂️', name: t('sub.uncategorized') }
  const c = categories.value.find((x) => String(x.id) === key)
  return c ? { icon: c.icon || '📁', name: c.name } : { icon: '📁', name: key }
}

function rebuild() {
  Object.keys(orderMap).forEach((k) => delete orderMap[k])
  const byCat = {}
  for (const s of subs.value) {
    const k = catKeyOf(s)
    ;(byCat[k] ||= []).push(s)
  }
  for (const k of Object.keys(byCat)) {
    byCat[k].sort((a, b) => (a.sort - b.sort) || (a.id - b.id))
    orderMap[k] = byCat[k].map((s) => s.id)
  }
  // 分类顺序：用户保存的顺序 → 其余出现的分类 → 未分类置底
  const present = new Set(Object.keys(orderMap))
  const saved = (auth.user?.category_order || []).map(String)
  const order = []
  for (const k of saved) if (present.has(k)) { order.push(k); present.delete(k) }
  const rest = [...present].filter((k) => k !== NONE)
    .sort((a, b) => {
      const ca = categories.value.find((x) => String(x.id) === a)
      const cb = categories.value.find((x) => String(x.id) === b)
      return ((ca?.sort ?? 999) - (cb?.sort ?? 999)) || (Number(a) - Number(b))
    })
  order.push(...rest)
  if (present.has(NONE)) order.push(NONE)
  catOrder.value = order
}

const search = ref('')
const grouped = computed(() => {
  const q = search.value.trim().toLowerCase()
  const match = (s) => !q || [s.name, s.plan, s.remark, s.url].some((v) => (v || '').toLowerCase().includes(q))
  return catOrder.value
    .filter((k) => orderMap[k] && orderMap[k].length)
    .map((k) => {
      const meta = catMeta(k)
      const items = orderMap[k].map((id) => subs.value.find((s) => s.id === id)).filter(Boolean).filter(match)
      return { key: k, icon: meta.icon, name: meta.name, items }
    })
    .filter((g) => g.items.length)  // 搜索时隐藏空分类
})

// 拖拽状态
let dragCatKey = null
let dragCard = null
const dragOverCat = ref(null)
const dragOverSub = ref(null)
function clearDrag() { dragCatKey = null; dragCard = null; dragOverCat.value = null; dragOverSub.value = null }

function onCatDragStart(key, e) {
  // 仅当不是从卡片发起时才作为分类拖拽
  if (dragCard) return
  dragCatKey = key
  if (e.dataTransfer) e.dataTransfer.effectAllowed = 'move'
}
function onCatDragOver(key) { if (dragCatKey && !dragCard) dragOverCat.value = key }
async function onCatDrop(key) {
  if (!dragCatKey || dragCard || dragCatKey === key) return clearDrag()
  const arr = [...catOrder.value]
  const from = arr.indexOf(dragCatKey)
  const to = arr.indexOf(key)
  if (from < 0 || to < 0) return clearDrag()
  arr.splice(to, 0, arr.splice(from, 1)[0])
  catOrder.value = arr
  clearDrag()
  // 持久化（只保存真实分类 id，未分类不存）
  const ids = arr.filter((k) => k !== NONE).map(Number)
  try { await auth.updateMe({ category_order: ids }) } catch { /* ignore */ }
}

function onCardDragStart(catKey, id, e) {
  dragCard = { catKey, id }
  if (e.dataTransfer) e.dataTransfer.effectAllowed = 'move'
}
function onCardDragOver(catKey, id) {
  if (dragCard && dragCard.catKey === catKey) dragOverSub.value = id
}
async function onCardDrop(catKey, id) {
  if (!dragCard || dragCard.catKey !== catKey || dragCard.id === id) return clearDrag()
  const arr = [...orderMap[catKey]]
  const from = arr.indexOf(dragCard.id)
  const to = arr.indexOf(id)
  if (from < 0 || to < 0) return clearDrag()
  arr.splice(to, 0, arr.splice(from, 1)[0])
  orderMap[catKey] = arr
  clearDrag()
  try { await api.post('/api/subscriptions/reorder', { ordered_ids: arr }) } catch { /* ignore */ }
}

/* ---------- 按钮排序 & 批量多选模式 ---------- */
function setManage(mode) {
  manage.value = manage.value === mode ? '' : mode
  if (manage.value !== 'select') selected.clear()
}
async function moveCat(key, dir) {
  const vis = grouped.value.map((g) => g.key)
  const vi = vis.indexOf(key)
  const targetKey = vis[vi + dir]
  if (vi < 0 || !targetKey) return
  const arr = [...catOrder.value]
  const from = arr.indexOf(key)
  const to = arr.indexOf(targetKey)
  if (from < 0 || to < 0) return
  arr.splice(to, 0, arr.splice(from, 1)[0])
  catOrder.value = arr
  const ids = arr.filter((k) => k !== NONE).map(Number)
  try { await auth.updateMe({ category_order: ids }) } catch { /* ignore */ }
}
async function moveSub(catKey, id, dir) {
  const group = grouped.value.find((g) => g.key === catKey)
  if (!group) return
  const visIds = group.items.map((s) => s.id)
  const vi = visIds.indexOf(id)
  const targetId = visIds[vi + dir]
  if (vi < 0 || targetId == null) return
  const arr = [...(orderMap[catKey] || [])]
  const from = arr.indexOf(id)
  const to = arr.indexOf(targetId)
  if (from < 0 || to < 0) return
  arr.splice(to, 0, arr.splice(from, 1)[0])
  orderMap[catKey] = arr
  try { await api.post('/api/subscriptions/reorder', { ordered_ids: arr }) } catch { /* ignore */ }
}

const visibleIds = computed(() => grouped.value.flatMap((g) => g.items.map((s) => s.id)))
const allVisibleSelected = computed(
  () => visibleIds.value.length > 0 && visibleIds.value.every((id) => selected.has(id))
)
const selectedRecurring = computed(
  () => subs.value.filter((s) => selected.has(s.id) && s.billing_type === 'recurring').map((s) => s.id)
)
function toggleSel(id) { selected.has(id) ? selected.delete(id) : selected.add(id) }
function toggleCat(g) {
  const all = g.items.every((s) => selected.has(s.id))
  for (const s of g.items) all ? selected.delete(s.id) : selected.add(s.id)
}
function toggleAllVisible() {
  const all = allVisibleSelected.value
  for (const id of visibleIds.value) all ? selected.delete(id) : selected.add(id)
}
async function runBulk(ids, fn) {
  if (!ids.length || bulkBusy.value) return
  bulkBusy.value = true
  let ok = 0
  let fail = 0
  try {
    for (const id of ids) {
      try {
        await fn(id)
        ok += 1
      } catch {
        fail += 1
      }
    }
    await load()
  } finally {
    bulkBusy.value = false
  }
  toast(fail ? t('sub.bulkPartial', { ok, fail }) : t('sub.bulkDone', { n: ok }), fail ? 'err' : 'ok')
  if (!fail) selected.clear()
}
function askBulkRenew() {
  if (!selectedRecurring.value.length) return
  renewTarget.value = null
  renewBulk.value = true
  renewMode.value = 'due'
}
function bulkSetActive(active) {
  runBulk([...selected], (id) => api.put(`/api/subscriptions/${id}`, { is_active: active }))
}
function bulkSetCategory(e) {
  const val = e.target.value
  e.target.value = ''
  if (!val) return
  const category_id = val === NONE ? null : Number(val)
  runBulk([...selected], (id) => api.put(`/api/subscriptions/${id}`, { category_id }))
}
function askBulkDelete() {
  if (!selected.size) return
  delTarget.value = null
  delBulk.value = true
  delPwd.value = ''
  delErr.value = ''
}

async function ensureIconLibrary(force = false) {
  if (!force && iconLibLoaded.value) return
  if (iconLibPromise) return iconLibPromise
  iconLibLoading.value = true
  iconLibErr.value = ''
  iconLibPromise = api.get('/api/icons/library')
    .then(({ data }) => {
      iconLib.value = data || []
      iconLibLoaded.value = true
    })
    .catch((e) => {
      iconLibErr.value = e.response?.data?.detail || t('sub.iconLibFailed')
    })
    .finally(() => {
      iconLibLoading.value = false
      iconLibPromise = null
    })
  return iconLibPromise
}

function onIconDetailsToggle(e) {
  if (e?.target?.open) ensureIconLibrary()
}

async function load() {
  const seq = ++loadSeq
  listErr.value = ''
  const params = filter.value ? { billing_type: filter.value } : {}
  try {
    const { data } = await api.get('/api/subscriptions', { params })
    if (seq !== loadSeq) return
    subs.value = data
    const valid = new Set(data.map((s) => s.id))
    for (const id of [...selected]) if (!valid.has(id)) selected.delete(id)
    rebuild()
  } catch (e) {
    if (seq !== loadSeq) return
    listErr.value = e.response?.data?.detail || t('sub.listLoadFailed')
    toast(listErr.value, 'err')
  }
}
function setFilter(f) { filter.value = f; load() }

async function openEditFromQuery() {
  const raw = route.query.edit
  if (!raw) return
  const targetId = Number(Array.isArray(raw) ? raw[0] : raw)
  const nextQuery = { ...route.query }
  delete nextQuery.edit
  router.replace({ query: nextQuery })
  if (!Number.isFinite(targetId)) return
  let target = subs.value.find((s) => s.id === targetId)
  if (!target) {
    try {
      const { data } = await api.get('/api/subscriptions')
      target = (data || []).find((s) => s.id === targetId)
    } catch { /* ignore */ }
  }
  if (target) openEdit(target)
}

function openNew() {
  form.value = blank(); formErr.value = ''; bundleMode.value = 'none'
  newBundleName.value = ''; suggestions.value = []; iconSearch.value = ''; showForm.value = true
  recomputeNext()
  ensureIconLibrary()
}
function openEdit(s) {
  suppressAuto = true
  form.value = {
    ...s,
    next_renewal_date: s.next_renewal_date || '',
    family_members: s.family_members || [],
    reminder_rules: normalizeReminderRules(s.reminder_rules, s.remind_days_before)
  }
  formErr.value = ''; suggestions.value = []
  iconSearch.value = ''
  bundleMode.value = s.bundle_id ? 'join' : 'none'
  newBundleName.value = ''
  showForm.value = true
  ensureIconLibrary()
  nextTick(() => { suppressAuto = false })
}

function onNameEsc(e) {
  if (suggestions.value.length) {
    e.stopPropagation()
    suggestions.value = []
  }
}

async function onNameInput() {
  const q = (form.value.name || '').toLowerCase().trim()
  if (q.length < 1) {
    suggestions.value = []
    return
  }
  if (!iconLibLoaded.value) await ensureIconLibrary()
  const latest = (form.value.name || '').toLowerCase().trim()
  suggestions.value = latest.length < 1 ? []
    : iconLib.value.filter((s) => s.name.toLowerCase().includes(latest)).slice(0, 6)
}
const filteredIconLib = computed(() => {
  const q = iconSearch.value.trim().toLowerCase()
  if (!q) return iconLib.value
  return iconLib.value.filter((item) =>
    [item.name, item.domain].some((value) => String(value || '').toLowerCase().includes(q))
  )
})
// 服务库分类 key -> 在用户分类名中查找的关键字
const CAT_KEYWORDS = {
  streaming: 'streaming', music: 'music', ai: 'ai', gaming: 'gaming', vps: 'vps',
  carrier: 'carrier', cloud: 'cloud', software: 'software', domain: 'domain',
  education: 'education', news: 'news', fitness: 'fitness', membership: 'membership'
}
function findCategoryByKey(key) {
  const kw = CAT_KEYWORDS[key]
  if (!kw) return null
  const hit = categories.value.find((c) => (c.name || '').toLowerCase().includes(kw))
  return hit ? hit.id : null
}
const isVpsCategory = computed(() => {
  const c = categories.value.find((x) => x.id === form.value.category_id)
  if (!c) return false
  return (c.name || '').toLowerCase().includes('vps') || (c.name || '').includes('服务器')
})

function pickService(s) {
  form.value.name = s.name
  form.value.icon = s.icon
  if (!form.value.url && s.website) form.value.url = s.website
  // 自动带出分类（按服务库分类映射到用户分类）
  if (s.category) {
    const cid = findCategoryByKey(s.category)
    if (cid) form.value.category_id = cid
  }
  suggestions.value = []
}

function openBrowser() {
  browserQ.value = ''
  browserCategory.value = ''
  showBrowser.value = true
  ensureIconLibrary()
}
const browserGroups = computed(() => {
  const groups = new Map()
  for (const s of iconLib.value) {
    const key = s.category || 'other'
    if (!groups.has(key)) {
      const labelKey = 'sub.serviceCategories.' + key
      groups.set(key, { key, label: te(labelKey) ? t(labelKey) : s.category_label || key, items: [] })
    }
    groups.get(key).items.push(s)
  }
  return [...groups.values()]
})
const groupedLib = computed(() => {
  const q = browserQ.value.trim().toLowerCase()
  const groups = browserCategory.value
    ? browserGroups.value.filter((group) => group.key === browserCategory.value)
    : browserGroups.value
  if (!q) return groups
  return groups
    .map((group) => ({
      ...group,
      items: group.items.filter((service) =>
        service.name.toLowerCase().includes(q) || (service.domain || '').toLowerCase().includes(q))
    }))
    .filter((group) => group.items.length)
})
function updateBrowserCategoryScroll() {
  const strip = browserCategoryStrip.value
  if (!strip) return
  browserCategoryScroll.previous = strip.scrollLeft > 1
  browserCategoryScroll.next = strip.scrollLeft + strip.clientWidth < strip.scrollWidth - 1
}
function scrollBrowserCategories(direction) {
  const strip = browserCategoryStrip.value
  strip.scrollBy({ left: direction * (strip.clientWidth - 48) })
}
watch(browserCategoryStrip, (strip, _, onCleanup) => {
  if (!strip) return
  updateBrowserCategoryScroll()
  const resize = new ResizeObserver(updateBrowserCategoryScroll)
  resize.observe(strip)
  onCleanup(() => resize.disconnect())
}, { flush: 'post' })
watch(browserGroups, updateBrowserCategoryScroll, { flush: 'post' })
watch([browserQ, browserCategory], () => {
  if (browserResults.value) browserResults.value.scrollTop = 0
}, { flush: 'post' })
function pickFromBrowser(s) { pickService(s); showBrowser.value = false }

function addMember() {
  const v = newMember.value.trim()
  if (v) { form.value.family_members.push(v); newMember.value = '' }
}

async function importIconUrl() {
  const url = iconUrl.value.trim()
  if (!url) return
  try {
    const defaultName = (form.value.name || '').trim()
    const payload = { url }
    if (defaultName) payload.library_name = defaultName
    if (form.value.url) payload.domain = form.value.url
    const { data } = await api.post('/api/icons/from-url', payload)
    form.value.icon = data.url; iconUrl.value = ''
    if (data.item) {
      iconLib.value.push(data.item)
      toast(t('sub.iconSavedToLibrary'))
    }
  } catch (e) { formErr.value = e.response?.data?.detail || 'Error' }
}
async function uploadIcon(e) {
  const file = e.target.files[0]
  if (!file) return
  try {
    const fd = new FormData()
    fd.append('file', file)
    // 订阅上传的图标同时写入当前用户的图标库，名称默认取订阅名称。
    const defaultName = (form.value.name || '').trim() || file.name.replace(/\.[^.]+$/, '')
    fd.append('library_name', defaultName)
    const { data } = await api.post('/api/icons/upload', fd)
    form.value.icon = data.url
    if (data.item) {
      iconLib.value.push(data.item)
      toast(t('sub.iconSavedToLibrary'))
    }
  } catch (err) {
    formErr.value = err.response?.data?.detail || 'Error'
  } finally {
    e.target.value = ''
  }
}

async function exportCsv() {
  try {
    const { data } = await api.get('/api/subscriptions/export.csv', { responseType: 'text' })
    const blob = new Blob([data], { type: 'text/csv;charset=utf-8' })
    const url = URL.createObjectURL(blob)
    const a = document.createElement('a')
    a.href = url; a.download = 'easysub-subscriptions.csv'
    document.body.appendChild(a); a.click(); a.remove(); URL.revokeObjectURL(url)
  } catch (e) { toast(e.response?.data?.detail || 'Error', 'err') }
}
async function importCsv(e) {
  const file = e.target.files[0]
  if (!file) return
  try {
    const content = await file.text()
    const { data } = await api.post('/api/subscriptions/import-csv', { content })
    toast(t('sub.csvImported', { n: data.imported }))
    load()
  } catch (err) { toast(err.response?.data?.detail || 'Error', 'err') } finally { e.target.value = '' }
}

async function save() {
  if (saving.value) return
  saving.value = true
  formErr.value = ''
  try {
    if (bundleMode.value === 'create' && newBundleName.value.trim()) {
      const { data } = await api.post('/api/bundles', { name: newBundleName.value.trim() })
      form.value.bundle_id = data.id
      bundles.value.push(data)
    } else if (bundleMode.value === 'none') {
      form.value.bundle_id = null
    }
    const payload = { ...form.value }
    payload.reminder_rules = payload.reminder_rules.map((rule) => {
      const normalized = { ...rule }
      normalizeRule(normalized)
      return normalized
    })
    payload.remind_days_before = legacyReminderDays(payload.reminder_rules)
    if (!payload.next_renewal_date) delete payload.next_renewal_date
    // 空日期串转 null，避免后端日期解析报错
    for (const k of ['trial_end', 'cancel_by']) if (!payload[k]) payload[k] = null
    for (const k of ['card_last4', 'card_expiry']) if (!payload[k]) payload[k] = null
    if (payload.id) await api.put(`/api/subscriptions/${payload.id}`, payload)
    else await api.post('/api/subscriptions', payload)
    showForm.value = false
    toast(t('settings.saved'))
    load()
  } catch (e) {
    formErr.value = e.response?.data?.detail || 'Error'
  } finally {
    saving.value = false
  }
}

/* ---------- 续费（支持单个与批量） ---------- */
function askRenew(s) { renewBulk.value = false; renewTarget.value = s; renewMode.value = 'due' }
function closeRenew() { renewTarget.value = null; renewBulk.value = false }
const previewToday = computed(() =>
  renewTarget.value ? toISO(addCycle(new Date(), renewTarget.value.cycle, renewTarget.value.cycle_count)) : ''
)
const previewDue = computed(() => {
  if (!renewTarget.value) return ''
  const base = renewTarget.value.next_renewal_date ? parseLocalDate(renewTarget.value.next_renewal_date) : new Date()
  const anchor = renewTarget.value.billing_anchor_day || base.getDate()
  return toISO(addCycle(base, renewTarget.value.cycle, renewTarget.value.cycle_count, anchor))
})
async function confirmRenew() {
  if ((!renewTarget.value && !renewBulk.value) || renewing.value) return
  renewing.value = true
  try {
    if (renewBulk.value) {
      const ids = [...selectedRecurring.value]
      const mode = renewMode.value
      closeRenew()
      await runBulk(ids, (id) => api.post(`/api/subscriptions/${id}/renew`, { mode }))
    } else {
      const { data } = await api.post(`/api/subscriptions/${renewTarget.value.id}/renew`, { mode: renewMode.value })
      toast(t('sub.renewOk', { date: data.next_renewal_date }))
      closeRenew()
      load()
    }
  } catch (e) {
    toast(e.response?.data?.detail || 'Error', 'err')
  } finally {
    renewing.value = false
  }
}

function askDelete(s) { delBulk.value = false; delTarget.value = s; delPwd.value = ''; delErr.value = '' }
function closeDelete() { delTarget.value = null; delBulk.value = false; delPwd.value = ''; delErr.value = '' }
async function confirmDelete() {
  if ((!delTarget.value && !delBulk.value) || deleting.value || !delPwd.value) return
  deleting.value = true
  delErr.value = ''
  try {
    if (delBulk.value) {
      const ids = [...selected]
      let ok = 0
      let fail = 0
      for (const id of ids) {
        try {
          await api.delete(`/api/subscriptions/${id}`, { data: { password: delPwd.value } })
          selected.delete(id)
          ok += 1
        } catch (e) {
          if (e.response?.status === 403) {
            delErr.value = e.response?.data?.detail || 'Error'
            return
          }
          fail += 1
        }
      }
      closeDelete()
      await load()
      toast(fail ? t('sub.bulkPartial', { ok, fail }) : t('sub.bulkDone', { n: ok }), fail ? 'err' : 'ok')
    } else {
      await api.delete(`/api/subscriptions/${delTarget.value.id}`, { data: { password: delPwd.value } })
      closeDelete()
      toast(t('sub.delete'))
      load()
    }
  } catch (e) {
    delErr.value = e.response?.data?.detail || 'Error'
  } finally {
    deleting.value = false
  }
}

watch(() => route.query.edit, (val) => {
  if (val) openEditFromQuery()
})

onMounted(async () => {
  const listTask = load()
  const [c, cat, m, b] = await Promise.allSettled([
    api.get('/api/currencies'),
    api.get('/api/categories'),
    api.get('/api/payment-methods'),
    api.get('/api/bundles')
  ])
  if (c.status === 'fulfilled') currencies.value = c.value.data
  if (cat.status === 'fulfilled') categories.value = cat.value.data
  if (m.status === 'fulfilled') methods.value = m.value.data
  if (b.status === 'fulfilled') bundles.value = b.value.data
  await listTask
  rebuild()
  await openEditFromQuery()
})
</script>

<style scoped>
.head { display: flex; justify-content: space-between; align-items: center; gap: 12px; }
h1 { margin-top: 0; }
.bar { display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; margin-bottom: 14px; }
.bar-acts { display: flex; align-items: center; gap: 6px; flex-wrap: wrap; }
.mode-btn, .sort-act { display: inline-flex; align-items: center; justify-content: center; gap: 5px; }
.mode-btn.active { background: var(--primary-soft); color: var(--primary); border-color: var(--primary); font-weight: 600; }
.btn-ico { width: 14px; height: 14px; display: inline-flex; flex-shrink: 0; }
.btn-ico :deep(svg) { width: 14px; height: 14px; }
.seg { display: inline-flex; background: var(--surface); border: 1px solid var(--border);
  border-radius: 8px; padding: 4px; }
.seg button { border: none; background: transparent; padding: 6px 14px; border-radius: 6px;
  cursor: pointer; color: var(--text-soft); }
.seg button.on { background: var(--primary); color: #fff; }
.drag-hint { font-size: 12px; }
.search-box { flex: 1; min-width: 160px; max-width: 320px; padding: 7px 12px; font-size: 13px;
  border: 1px solid var(--border); border-radius: 10px; background: var(--surface); color: var(--text); }
.err { color: var(--danger); font-size: 13px; }
.ico { width: 18px; height: 18px; vertical-align: middle; border-radius: 4px; }
.auto-tip { color: var(--primary); font-size: 11px; }
.field-title { display: flex; align-items: center; justify-content: space-between; gap: 8px; }
.field-title label { margin: 0; }
.icon-btn { display: inline-flex; align-items: center; justify-content: center; width: 32px; height: 32px;
  padding: 7px; border: 1px solid var(--border); border-radius: 6px; background: var(--surface); color: var(--text-soft); cursor: pointer; }
.icon-btn:hover { color: var(--primary); border-color: var(--primary); background: var(--primary-soft); }
.danger-icon:hover { color: var(--danger); border-color: var(--danger); background: color-mix(in srgb, var(--danger) 10%, var(--surface)); }

/* 分类分组 */
.cat-group { margin-bottom: 22px; border-radius: 14px; transition: outline .12s; outline: 2px dashed transparent; }
.cat-group.drop-cat { outline-color: var(--primary); outline-offset: 4px; }
.cat-head { display: flex; align-items: center; gap: 8px; padding: 6px 4px 12px; cursor: grab; }
.cat-head .grip { color: var(--text-soft); cursor: grab; }
.cat-ico { font-size: 18px; }
.cat-name { font-weight: 700; font-size: 16px; }
.cat-count { background: var(--surface-2); color: var(--text-soft); border-radius: 20px;
  padding: 1px 9px; font-size: 12px; }
.cat-sort { display: inline-flex; gap: 4px; margin-left: auto; }
.cat-sel-btn { margin-left: auto; }
.sm-btn { width: 28px; height: 28px; padding: 5px; }
.sm-btn:disabled { opacity: .35; cursor: not-allowed; }

/* 放大后的订阅卡片 */
.sub-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(300px, 100%), 1fr)); gap: 16px; }
.sub-card { padding: 18px; cursor: grab; position: relative; overflow: hidden; min-width: 0; max-width: 100%;
  transition: transform .25s cubic-bezier(.2,.8,.2,1), box-shadow .25s ease, border-color .2s ease; }
/* 悬停动感：上浮 + 轻微放大 + 渐变高光描边 + 顶部光带扫过 */
.sub-card::after { content: ''; position: absolute; top: 0; left: -60%; width: 40%; height: 100%;
  background: linear-gradient(100deg, transparent, color-mix(in srgb, var(--primary) 14%, transparent), transparent);
  transform: skewX(-18deg); opacity: 0; transition: opacity .3s; pointer-events: none; }
.sub-card:hover { transform: translateY(-6px) scale(1.015); box-shadow: var(--shadow-lg);
  border-color: color-mix(in srgb, var(--primary) 45%, var(--border)); }
.sub-card:hover::after { opacity: 1; animation: sheen .8s ease; }
@keyframes sheen { from { left: -60%; } to { left: 130%; } }
.sub-card:hover .sc-ico { transform: scale(1.08) rotate(-3deg); }
.sub-card:active { cursor: grabbing; transform: scale(.99); }
.sub-card.inactive { opacity: .55; }
.sub-card.expired { border-color: var(--danger); box-shadow: 0 0 0 1px var(--danger), var(--shadow); }
.sub-card.soon { border-color: var(--warning); box-shadow: 0 0 0 1px var(--warning), var(--shadow); }
.sub-card.drop-card { border-color: var(--primary); box-shadow: 0 0 0 2px var(--primary-soft); }
.sub-card.selecting { cursor: pointer; }
.sub-card.picked { border-color: var(--primary); background: color-mix(in srgb, var(--primary-soft) 55%, var(--surface));
  box-shadow: 0 0 0 2px var(--primary-soft), var(--shadow); }
.sc-check { width: 18px; height: 18px; margin: 0; flex-shrink: 0; accent-color: var(--primary); cursor: pointer; }
.bulk-bar { position: sticky; bottom: 16px; z-index: 30; margin-top: 16px; padding: 10px 14px;
  display: flex; align-items: center; flex-wrap: wrap; gap: 8px;
  background: color-mix(in srgb, var(--surface) 94%, transparent); border: 1px solid var(--primary);
  border-radius: 14px; box-shadow: var(--shadow-lg); backdrop-filter: blur(12px); -webkit-backdrop-filter: blur(12px); }
.bulk-n { font-weight: 600; font-size: 14px; padding: 0 4px; color: var(--primary); }
.bulk-sep { flex: 1; min-width: 8px; }
.bulk-cat { width: auto; min-width: 130px; max-width: 200px; padding: 5px 10px; font-size: 13px; border-radius: 8px; }
.sc-head { display: flex; align-items: center; gap: 12px; }
.sc-ico { width: 44px; height: 44px; border-radius: 12px; object-fit: contain; border: 1px solid var(--border);
  flex-shrink: 0; background: var(--surface-2); transition: transform .25s cubic-bezier(.2,.8,.2,1); }
.sc-ico.emoji { display: flex; align-items: center; justify-content: center; font-size: 26px; }
.sc-title { flex: 1; min-width: 0; }
.sc-name { font-weight: 600; font-size: 17px; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.sc-plan { font-size: 12px; }
.sc-amount { font-size: 28px; font-weight: 700; margin: 14px 0 8px; letter-spacing: -.02em; }
.sc-amount .cur { font-size: 15px; font-weight: 500; }
.sc-amount .cycle { font-size: 14px; font-weight: 500; }
.expired-banner { background: var(--danger); color: #fff; font-size: 12px; font-weight: 600;
  border-radius: 8px; padding: 4px 10px; display: inline-block; margin-bottom: 8px; }
.soon-banner { background: var(--warning); color: #fff; font-size: 12px; font-weight: 600;
  border-radius: 8px; padding: 4px 10px; display: inline-block; margin-bottom: 8px; }
.sc-remark { background: var(--primary-soft); color: var(--primary); border-radius: 8px;
  padding: 6px 10px; font-size: 13px; margin-bottom: 8px; line-height: 1.4;
  word-break: break-word; }
.sc-rows { display: flex; flex-direction: column; gap: 6px; font-size: 13px; min-width: 0; }
.sc-row { display: flex; justify-content: space-between; gap: 8px; min-width: 0; }
.mono { font-family: ui-monospace, "Cascadia Code", Consolas, monospace; font-size: 12px; }
.sc-row > span:first-child { flex-shrink: 0; }
.sc-row > span:last-child { min-width: 0; text-align: right; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
.due.soon { color: var(--warning); font-weight: 600; }
.due.overdue { color: var(--danger); font-weight: 700; }
.tag.one_time { background: #fef3c7; color: #b45309; }
.sc-acts { display: flex; gap: 6px; margin-top: 16px; padding-top: 12px; border-top: 1px solid var(--border); }
.sc-acts .btn { flex: 1; }

/* 续费弹窗单选 */
.opt { display: flex; align-items: flex-start; gap: 10px; border: 1px solid var(--border); border-radius: 10px;
  padding: 12px; margin-top: 10px; cursor: pointer; font-size: 14px; color: var(--text); width: auto; }
.opt.on { border-color: var(--primary); background: var(--primary-soft); }
.opt input { width: auto; margin-top: 3px; }
.opt-d { font-size: 12px; margin-top: 3px; }

/* 表单内复用样式 */
.sub-form-modal { display: flex; flex-direction: column; padding: 0; overflow: hidden; }
.modal-head { display: flex; align-items: center; justify-content: space-between; gap: 10px;
  padding: 16px 20px; border-bottom: 1px solid var(--border); background: var(--surface); flex-shrink: 0; }
.modal-head h3 { margin: 0; font-size: 17px; }
.modal-body { flex: 1; overflow-y: auto; padding: 16px 20px; -webkit-overflow-scrolling: touch; }
.modal-foot { padding: 12px 20px; border-top: 1px solid var(--border); background: var(--surface); flex-shrink: 0; }
.modal-foot-btns { display: flex; justify-content: flex-end; gap: 10px; }
.browser-search { padding: 12px 20px; flex-shrink: 0; border-bottom: 1px solid var(--border); }
.browser-search p { font-size: 13px; margin: 0 0 8px; }
.browser-categories { display: flex; align-items: center; gap: 6px; margin-top: 10px; }
.category-strip { display: flex; flex: 1; min-width: 0; gap: 6px; overflow-x: auto; scrollbar-width: none;
  overscroll-behavior-x: contain; scroll-behavior: smooth; padding: 2px; }
.category-filter, .category-arrow { display: inline-flex; align-items: center; justify-content: center; flex: 0 0 auto;
  min-height: 34px; border: 1px solid var(--border); border-radius: 8px; background: var(--surface);
  color: var(--text-soft); font: inherit; font-size: 13px; cursor: pointer; }
.category-filter { padding: 0 10px; white-space: nowrap; }
.category-arrow { width: 30px; padding: 0; }
.category-arrow.previous .btn-ico { transform: rotate(180deg); }
.category-filter:hover, .category-arrow:not(:disabled):hover { color: var(--primary); border-color: var(--primary); }
.category-filter[aria-pressed="true"] { color: var(--primary); background: var(--primary-soft); border-color: var(--primary); font-weight: 600; }
.category-arrow:disabled { opacity: .4; cursor: default; }
.category-filter:focus-visible, .category-arrow:focus-visible { outline: 2px solid var(--primary); outline-offset: 1px; }
@media (prefers-reduced-motion: reduce) {
  .category-strip { scroll-behavior: auto; }
}

.svc-top { display: grid; grid-template-columns: 44px minmax(0, 2fr) minmax(0, 1fr); gap: 10px; align-items: end; }
.svc-name-wrap { position: relative; min-width: 0; }
.svc-plan-wrap { min-width: 0; }
.form-2col { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 10px; }
.form-2col > div, .form-3col > div { min-width: 0; }
.form-3col { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: 10px; }

.block { border: 1px solid var(--border); border-radius: 10px; padding: 12px; margin-bottom: 12px; }
.block-t { font-size: 13px; font-weight: 600; color: var(--primary); margin-bottom: 6px; }
.reminder-rules { flex: 1 1 100%; min-width: 0; }
.rules-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 12px; margin-bottom: 8px; }
.rules-actions { display: flex; align-items: center; gap: 6px; flex-shrink: 0; }
.rules-hint { margin-top: 3px; font-size: 12px; line-height: 1.45; }
.rule-row { display: grid; grid-template-columns: 82px minmax(96px, 1fr) 76px 74px 32px; gap: 6px; align-items: center; margin-top: 6px; }
.rule-row input, .rule-row select { min-width: 0; }
.rule-enabled { display: inline-flex; align-items: center; gap: 5px; width: auto; margin: 0; color: var(--text); font-size: 12px; white-space: nowrap; }
.rule-enabled input { width: auto; margin: 0; }
.icon-pick { display: flex; align-items: flex-end; }
.ico-lg { width: 40px; height: 40px; border-radius: 8px; object-fit: contain; border: 1px solid var(--border); }
.ico-lg.emoji { display: flex; align-items: center; justify-content: center; font-size: 24px; }
.suggest { position: absolute; z-index: 5; left: 0; right: 0; background: var(--surface);
  border: 1px solid var(--border); border-radius: 8px; box-shadow: var(--shadow); margin-top: 2px; }
.suggest-i { display: flex; align-items: center; gap: 8px; padding: 7px 10px; cursor: pointer; font-size: 14px; }
.suggest-i:hover { background: var(--primary-soft); }
.icon-lib summary { cursor: pointer; font-size: 13px; color: var(--text-soft); }
.icon-search { margin: 0 0 8px; }
.lib-grid { display: grid; grid-template-columns: repeat(auto-fill, 34px); gap: 8px; max-height: 140px; overflow: auto; }
.lib-ico { width: 30px; height: 30px; border-radius: 6px; padding: 3px; border: 1px solid var(--border); cursor: pointer; object-fit: contain; }
.lib-ico:hover { border-color: var(--primary); }
.icon-empty { font-size: 12px; padding: 4px 0; }
.chips { display: flex; flex-wrap: wrap; gap: 6px; margin-bottom: 8px; }
.chip { background: var(--primary-soft); color: var(--primary); padding: 3px 8px; border-radius: 16px; font-size: 13px; }
.radio-row { gap: 18px; }
.rb { display: flex; align-items: center; gap: 6px; width: auto; margin: 0; font-size: 14px; color: var(--text); }
.rb input { width: auto; }

.browser .modal { width: 680px; height: min(680px, 92dvh); }
.browser .modal-body { min-height: 0; overscroll-behavior-y: contain; }
.lib-group + .lib-group { margin-top: 14px; }
.lib-group-t { font-size: 13px; font-weight: 600; color: var(--text-soft); margin-bottom: 8px; }
.svc-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(140px, 100%), 1fr)); gap: 8px; }
.svc { display: flex; align-items: center; gap: 8px; padding: 8px 10px; border: 1px solid var(--border);
  border-radius: 10px; background: var(--surface); cursor: pointer; font-size: 13px; color: var(--text);
  text-align: left; transition: border-color .12s, background .12s; min-width: 0; }
.svc:hover { border-color: var(--primary); background: var(--primary-soft); }
.svc-ico { width: 22px; height: 22px; border-radius: 5px; object-fit: contain; flex-shrink: 0; }
.svc span { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }

@media (max-width: 860px) {
  .bulk-bar { bottom: calc(74px + env(safe-area-inset-bottom)); padding: 10px; gap: 6px; }
  .bulk-sep { display: none; }
  .bulk-cat { flex: 1 1 100%; max-width: none; }
  .bulk-bar .btn { flex: 1 1 auto; }
}
@media (max-width: 720px) {
  .head { flex-wrap: wrap; }
  .bar { flex-direction: column; align-items: stretch; gap: 8px; }
  .seg { display: flex; width: 100%; }
  .seg button { flex: 1; padding: 7px 6px; font-size: 13px; }
  .search-box { max-width: none; width: 100%; }
  .bar-acts { width: 100%; }
  .bar-acts > * { flex: 1 1 auto; justify-content: center; text-align: center; }
  .drag-hint { display: none; }
  .sub-grid { grid-template-columns: minmax(0, 1fr); gap: 12px; }
  .sub-card { padding: 15px; cursor: default; }
  .sub-card:hover { transform: none; }
  .sub-card:hover::after { display: none; }
  .sc-name { font-size: 16px; }
  .sc-amount { font-size: 24px; margin: 10px 0 6px; }
  .sc-acts { flex-wrap: wrap; }
  .sub-form-modal { max-height: 92dvh; }
  .modal-head { padding: 14px 16px; }
  .modal-body { padding: 12px 14px; }
  .modal-foot { padding: 10px 14px calc(12px + env(safe-area-inset-bottom)); }
  .modal-foot-btns .btn { flex: 1; }
  .browser-search { padding: 10px 14px; }
  .browser .modal { width: 100%; }
  .svc-top { grid-template-columns: 44px minmax(0, 1fr); gap: 8px 10px; }
  .svc-plan-wrap { grid-column: 1 / -1; }
  .form-3col { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .form-3col > div:first-child { grid-column: 1 / -1; }
  .lib-grid { grid-template-columns: repeat(auto-fill, 38px); gap: 8px; }
  .lib-ico { width: 38px; height: 38px; padding: 4px; }
  .rules-head { flex-direction: column; align-items: stretch; }
  .reminder-rules { min-width: 100%; }
  .rule-row { grid-template-columns: 1.2fr 0.75fr 0.95fr; gap: 6px; padding: 8px; border: 1px solid var(--border); border-radius: 8px; background: var(--surface-2); }
  .rule-enabled { grid-column: 1 / 3; }
  .rule-row > .icon-btn { grid-column: 3; grid-row: 1; justify-self: end; }
}
</style>
