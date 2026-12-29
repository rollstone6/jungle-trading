// 只运行真实页面脚本中的相关函数。使用模拟表单和网络，不读账户或持仓。
const assert = require('node:assert/strict');
const fs = require('node:fs');
const test = require('node:test');
const vm = require('node:vm');
const source = fs.readFileSync('static/backtest-page.js','utf8');

function section(start, end) {
    const i = source.indexOf(start), j = source.indexOf(end, i);
    assert.ok(i >= 0 && j > i, start);
    return source.slice(i, j);
}
function fixture() {
    const nodes = new Map(), requests = [], timers = [];
    const node = id => {
        if (!nodes.has(id)) nodes.set(id, {
            id, style:{}, dataset:{}, validity:{valid:true}, classList:{toggle(){}},
            addEventListener(event, fn) { this[event] = fn; },
            setAttribute(key, value) { this[key] = value; },
            removeAttribute(key) { delete this[key]; },
            focus() { this.focused = true; },
        });
        return nodes.get(id);
    };
    const ctx = {
        document: {getElementById:node, querySelectorAll:()=>[]},
        setTimeout(fn) { timers.push(fn); return fn; },
        clearTimeout() {},
        fetch(url) {
            return new Promise(resolve => requests.push({url, reply(data) {
                resolve({ok:true, json:async()=>data});
            }}));
        },
    };
    return {ctx, node, requests, timers};
}

test('回测保留零手续费和本金小数，非法费率或空本金定位到首个错误框', () => {
    const {ctx,node} = fixture();
    vm.runInNewContext(section('function readAmounts()', '// 常规回测'),ctx);
    const cash = node('initial-cash'), fee = node('commission');
    cash.valueAsNumber = 100000.75;
    fee.valueAsNumber = 0;
    assert.equal(ctx.readAmounts().commission,0);
    assert.equal(ctx.readAmounts().initialCash,100000.75);
    for (const invalid of [NaN,-.001,1]) {
        fee.valueAsNumber = invalid;
        assert.equal(ctx.readAmounts(),null);
        assert.equal(fee['aria-invalid'],'true');
        assert.ok(fee.focused);
    }
    cash.valueAsNumber = NaN;
    assert.equal(ctx.readAmounts(),null);
    assert.ok(cash.focused);
    assert.match(node('initial-cash-error').textContent,/0.01/);
});

test('均线参数扫描须主动启动，切换范围后旧轮询不得覆盖当前结果',async () => {
    const {ctx,node,requests,timers} = fixture();
    vm.runInNewContext(section('const sweepState =', '// 初始化') + '\nthis.state=sweepState;',ctx);
    assert.equal(requests.length,0);
    const first=ctx.startSweep(false);
    requests[0].reply({status:'scanning'});
    await first;
    const slow = timers.shift()();
    ctx.stopSweepPoll();
    ctx.state.scope = 'market';
    const next=ctx.startSweep(false);
    const ready = {status:'ready',grid:{fast:[],slow:[]},matrix:[],stock_count:3,asOf:'2026-12-28'};
    requests[2].reply({...ready,scope:'market'});
    await next;
    requests[1].reply({...ready,scope:'held'});
    await slow;
    assert.match(node('sweep-summary').innerHTML,/成交额前 300/);
    assert.equal(node('sweep-run').disabled,false);
});

test('矩阵按收益率循环排序，保留列焦点，未知值置后，名称按文本展示', () => {
    const {ctx,node} = fixture();
    const matrix=node('mtx');
    matrix.querySelectorAll=()=>[node('sort')];
    vm.runInNewContext(section('const escapeText', 'const signalQuery')+
        section('let _mtxs =', '// ===== 回测可视化')+'\nthis.tables = _mtxs;',ctx);
    ctx.tables.mtx = {strats:[{display:'<实验>'}], orig:['A','B','C'], dir:0, col:-1,
        sts:{A:{name:'甲'},B:{name:'乙'},C:{name:'丙'}},
        byStock:{A:{0:{result:{success:true,total_return:1}}}, B:{}, C:{0:{result:{success:true,total_return:2}}}}};
    ctx.mtxSortCol(0,'mtx');
    assert.match(matrix.innerHTML,/aria-sort="descending"/);
    assert.match(matrix.innerHTML,/&lt;实验&gt;.*丙.*甲.*乙/s);
    assert.ok(node('sort').focused);
    ctx.mtxSortCol(0,'mtx');
    assert.match(matrix.innerHTML,/aria-sort="ascending".*甲.*丙.*乙/s);
    ctx.mtxSortCol(0,'mtx');
    assert.doesNotMatch(matrix.innerHTML,/aria-sort=/);
    assert.match(matrix.innerHTML,/甲.*乙.*丙/s);
});

test('回撤按绝对值标领先，缺失夏普不按零值参与比较', () => {
    const ctx = {PERIOD_LABELS:{'1d':'日线'}};
    vm.runInNewContext(section('const escapeText', 'const signalQuery')+
        section('const CMP_ROWS', 'function renderCompare('),ctx);
    const row=(dd,sr)=>({display:'策略',engine:'quant',result:{max_drawdown:dd,sharpe_ratio:sr}});
    const html=ctx.cmpTableHtml([row(6,-1),row(4,null)],'日线');
    assert.match(html,/4% ★/);
    assert.match(html,/-1 ★/);
    assert.doesNotMatch(html,/null|undefined|NaN/);
});
