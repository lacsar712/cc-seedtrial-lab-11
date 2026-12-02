export const dusView = `
<section class="view" v-if="tab===4">
  <header class="view-head"><h2>DUS 审查</h2><p class="muted">特异性 · 一致性 · 稳定性；核心性状齐套 + 三柱达标后方可封存</p></header>
  <details class="help-block">
    <summary>封存前置说明</summary>
    <p>覆盖口径以性状记载服务的全量核心性状（T-PH/T-HD/T-YL/T-RS/T-GL 共 5 种）为准，DUS 审查服务封存时同事务联检，不得只数「≥3 种」。</p>
    <p>三柱分数须同时达标，且田间重复小区与核心性状覆盖足够，才允许封存；覆盖不足时封存按钮禁用、服务端同样 409 拒写。</p>
    <p>历史遗留的已封存行若覆盖不齐，状态灯按 coverage_mismatch 显红「覆盖不符」，不得凭 sealed 状态亮假绿。</p>
    <p>封存后禁止改口；未齐套时正式审定证册保持零增，只能先落影子草案；封存与发证共用「覆盖封存互斥」锁。</p>
  </details>
  <div class="panel" v-if="canDispatch">
    <h3>提交审查分</h3>
    <div class="toolbar">
      <select v-model.number="dusForm.season_id"><option v-for="s in seasons" :key="s.id" :value="s.id">{{ s.code }}</option></select>
      <select v-model.number="dusForm.variety_id"><option v-for="v in varieties" :key="v.id" :value="v.id">{{ v.name }}</option></select>
      <label class="muted">特异性</label>
      <input v-model.number="dusForm.specificity" type="number" step="0.01" min="0" max="1" />
      <label class="muted">一致性</label>
      <input v-model.number="dusForm.uniformity" type="number" step="0.01" min="0" max="1" />
      <label class="muted">稳定性</label>
      <input v-model.number="dusForm.stability" type="number" step="0.01" min="0" max="1" />
      <button class="btn accent" @click="saveDus">保存审查</button>
    </div>
    <p class="hint">审查中可改分；已封存应拒改。封存按钮只对审查中、三柱可读且性状覆盖齐套的行亮起。</p>
  </div>
  <table class="data-table stripe">
    <thead><tr><th>季</th><th>品种</th><th>特异</th><th>一致</th><th>稳定</th><th>性状覆盖</th><th>状态</th><th></th></tr></thead>
    <tbody>
      <tr v-for="d in dusList" :key="d.id">
        <td>{{ d.season_code }}</td><td>{{ d.variety_name }}</td>
        <td class="num">{{ d.specificity }}</td><td class="num">{{ d.uniformity }}</td><td class="num">{{ d.stability }}</td>
        <td>
          <span class="pill" :class="d.coverage_complete ? 'ok' : 'bad'"
                :title="d.coverage_complete ? ('核心性状齐套 ' + d.trait_kinds + '/' + d.required_count) : ('缺核心性状：' + (d.missing_traits || []).join('、'))">
            <template v-if="d.coverage_complete">齐套 {{ d.trait_kinds }}/{{ d.required_count }}</template>
            <template v-else>缺 {{ (d.missing_traits || []).join('、') }}（{{ d.trait_kinds }}/{{ d.required_count }}）</template>
          </span>
        </td>
        <td>
          <span class="pill" :class="d.coverage_mismatch ? 'bad' : (d.status==='sealed'?'ok':(d.status==='rejected'?'bad':'warn'))">
            {{ d.coverage_mismatch ? '覆盖不符·封存存疑' : (d.status_label || (d.status==='sealed'?'已封存':(d.status==='rejected'?'未通过':'审查中'))) }}
          </span>
        </td>
        <td>
          <button class="btn sm"
                  v-if="canDispatch && d.status==='reviewing'"
                  :disabled="!d.coverage_complete"
                  :title="d.coverage_complete ? '覆盖齐套，可封存' : ('性状覆盖不足，缺 ' + (d.missing_traits || []).join('、'))"
                  @click="sealDus(d.id)">封存</button>
          <span class="muted" v-else-if="canDispatch && d.status==='reviewing' && !d.coverage_complete">覆盖不足禁封</span>
        </td>
      </tr>
    </tbody>
  </table>
  <p class="hint">覆盖数据由性状记载服务 /api/phenotypes/coverage 与 DUS 列表同口径下发：coverage_complete=false 即缺性状，coverage_mismatch=true 表示已封存但覆盖不齐（事故假绿），页面一律显红。</p>
</section>`;
