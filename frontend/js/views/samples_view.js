window.OASamples = {
  props: ["refreshKey"],
  data() { return { rows: [], err: "", loading: false, filter: "" }; },
  computed: {
    filtered() {
      const q = this.filter.trim().toLowerCase();
      if (!q) return this.rows;
      return this.rows.filter((r) => JSON.stringify(r).toLowerCase().includes(q));
    }
  },
  watch: { refreshKey() { this.load(); } },
  async mounted() { await this.load(); },
  methods: {
    async load() {
      this.loading = true;
      try { this.rows = await OAApi.samples(); this.err = ""; }
      catch (e) { this.err = e.message; }
      finally { this.loading = false; }
    },
    rowClass(row) {
      const s = row.status;
      if (s === "sealed" || s === "locked" || s === "posted" || s === "released") return "row-ok";
      if (s === "draft" || s === "open" || s === "running") return "row-warn";
      if (s === "rejected" || s === "voided") return "row-bad";
      return "";
    },
    certCell(row) {
      // 铜样专席口径：SMP 票未封条时品位证栏须留白
      if (row.status !== "sealed") return "";
      return row.official_cert_code || "";
    }
  },
  template: `
  <div class="view-samples">
    <div class="view-head">
      <h2 class="section-title">封样台账</h2>
      <input class="filter-input" v-model="filter" placeholder="筛选关键字…" />
    </div>
    <div class="msg err" v-if="err">{{ err }}</div>
    <p class="hint" v-if="loading">加载中…</p>
    <div class="table-wrap" v-else>
      <table class="data-table">
        <thead><tr><th>code</th><th>lot_code</th><th>status</th><th>weight_kg</th><th>sealed_at</th><th>品位证</th></tr></thead>
        <tbody>
          <tr v-for="row in filtered" :key="row.id" :class="rowClass(row)">
            <td>{{ row.code }}</td><td>{{ row.lot_code }}</td><td>{{ row.status }}</td><td>{{ row.weight_kg }}</td><td>{{ row.sealed_at }}</td><td>{{ certCell(row) }}</td>
          </tr>
        </tbody>
      </table>
      <p class="foot" v-if="!filtered.length">暂无记录。</p>
      <p class="foot">共 {{ filtered.length }} 条 · 接口 /api/samples</p>
    </div>
    <section class="panel help">
      <h3>业务提示</h3>
      <p>未封样禁止出正式品位证：封条态与品位证正式册同票勾稽，未封样整笔拒写回滚、正式册零增。</p>
      <p>SMP 票未封条时品位证栏留白；封样厅只核封条与证号双栏。</p>
    </section>
  </div>`
};
