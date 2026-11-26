        import {request} from '../api.js';
        import {el} from '../dom.js';
        import {dataView, status, titleBlock} from '../widgets.js';
        import {actionForm} from '../controls.js';

        const page = {
  "title": "坏页样本与模型试训",
  "module": "样本资格与坏页模型",
  "caption": "闭卷样本台账、试训任务与候选模型",
  "detail": "复核员可试训坏页模型，也可撤出坏页标错的闭卷册。轮流留出一整册检验，候选版坏页计数偏差低于同批常量基线才发布；撤样会一并停用曾用该册训练或验证的模型。",
  "path": "/volume_samples",
  "columns": [
    {
      "name": "volume",
      "label": "闭卷册号"
    },
    {
      "name": "title",
      "label": "馆藏名称"
    },
    {
      "name": "sample_code",
      "label": "样本台账号"
    },
    {
      "name": "sample_state",
      "label": "样本状态"
    },
    {
      "name": "eligible",
      "label": "当前合格"
    },
    {
      "name": "segment_count",
      "label": "在册页段"
    },
    {
      "name": "withdrawn_reason",
      "label": "撤出原因"
    },
    {
      "name": "withdrawn_by",
      "label": "撤出操作人"
    }
  ],
  "layout": "split",
  "view": "table",
  "actions": [
    {
      "name": "start_trial",
      "label": "试训坏页模型",
      "path": "/training_jobs/start-trial",
      "fields": [
        {
          "name": "code",
          "label": "试训任务号 TJ-",
          "kind": "text",
          "initial": "TJ-001"
        }
      ],
      "help": "冻结当前合格闭卷样本，轮流留出一整册做检验；拟合中断恢复仍沿用原样本。",
      "roles": [
        "reviewer"
      ],
      "success": "试训已排队"
    },
    {
      "name": "publish_candidate",
      "label": "发布候选模型",
      "path": "/bad_page_models/publish",
      "fields": [
        {
          "name": "code",
          "label": "试训任务号",
          "kind": "text",
          "initial": "TJ-001"
        }
      ],
      "help": "发布前重查样本资格，且坏页计数偏差必须低于同批常量基线，否则拒绝发布。",
      "roles": [
        "reviewer"
      ],
      "success": "候选版已发布"
    },
    {
      "name": "withdraw_sample",
      "label": "撤出坏页标错闭卷册",
      "path": "/volume_samples/withdraw",
      "fields": [
        {
          "name": "code",
          "label": "样本台账号 VS-",
          "kind": "text",
          "initial": "VS-MS-006"
        },
        {
          "name": "reason",
          "label": "撤出原因",
          "kind": "text",
          "initial": "坏页标注错误"
        }
      ],
      "help": "撤样立即停用所有曾拿该册训练或验证的模型，并停止含该册的排队试训。",
      "roles": [
        "reviewer"
      ],
      "success": "样本已撤出"
    }
  ]
};

        export const {title} = page;
        export const key = "sample_registry";

        const jobColumns = [
          {name: 'code', label: '试训任务号'},
          {name: 'state', label: '任务状态'},
          {name: 'requested_by', label: '发起人'},
          {name: 'snapshot_hash', label: '冻结样本哈希'},
          {name: 'detail', label: '备注'}
        ];
        const modelColumns = [
          {name: 'code', label: '模型编号'},
          {name: 'job_ref', label: '来源试训'},
          {name: 'status', label: '模型状态'},
          {name: 'holdout_volumes', label: '留册折数'},
          {name: 'model_count_abs_error', label: '候选版坏页计数偏差'},
          {name: 'constant_count_abs_error', label: '常量基线偏差'},
          {name: 'sample_volumes', label: '在册样本册'},
          {name: 'retired_reason', label: '停用原因'}
        ];

        export async function render(root, role) {
          const panel = el('section', {class:'ledger', 'aria-label':page.caption});
          const refresh = async () => {
            try {
              const [samples, jobs, models] = await Promise.all([
                request('/volume_samples'), request('/training_jobs'), request('/bad_page_models')]);
              panel.replaceChildren(
                el('h2', {}, page.caption),
                el('h3', {}, '闭卷样本台账'), dataView(samples, page.columns, page.view),
                el('h3', {}, '试训任务'), dataView(jobs, jobColumns, page.view),
                el('h3', {}, '坏页模型候选与发布版'), dataView(models, modelColumns, page.view));
            } catch (error) { panel.replaceChildren(status(error.message, 'error')); }
          };
          const actions = page.actions.filter(x => x.roles.includes(role));
          root.replaceChildren(titleBlock(page.module, page.title, page.detail),
            el('div',{class:'work '+page.layout}, panel,
              actions.length ? el('section',{class:'actions'},actions.map(x => actionForm(x, refresh))) : null));
          await refresh();
        }
