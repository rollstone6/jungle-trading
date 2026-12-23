const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const src = fs.readFileSync('static/app.js', 'utf8');
const {kNineTurn, kNineDisplay, kNineLabel} = new Function(
  src.slice(src.indexOf('function kNineTurn('), src.indexOf('function kCrossSignals(')) +
  'return {kNineTurn,kNineDisplay,kNineLabel};')();

function series(n, direction = 1) {
  return Array.from({length: n+4}, (_,i) => ({close: 30+i*direction}));
}
const seq = n => Array.from({length:n}, (_,i) => i+1);

test('1–5 隐藏但原始计数保留，6–8 补显，双向一致', () => {
  for (const [dir,side] of [[1,'high'],[-1,'low']]) {
    for (let n=1;n<=8;n++) {
      const points = series(n,dir);
      assert.deepEqual(kNineTurn(points)[side].slice(4), seq(n));
      assert.deepEqual(kNineDisplay(points)[side].slice(4), n<6 ? Array(n).fill(0) : seq(n));
    }
  }
});
test('相等或反向会清掉未完成序列，反向从 1 开始', () => {
  for (const n of [5,6,7,8]) {
    const p = series(n);
    const equal = p.at(-4).close;
    for (const close of [equal, equal-1]) {
      const bars = [...p,{close}];
      assert.ok(kNineDisplay(bars).high.every(x=>!x));
      assert.equal(kNineTurn(bars).low.at(-1), Number(close<equal));
    }
  }
});
test('满九不重复，同方向延续及后续反转均保留完整九转', () => {
  const p = series(14);
  p.push(...series(6,-1).slice(0,6));
  const result = kNineDisplay(p);
  assert.deepEqual(result.high.filter(Boolean),seq(9));
  assert.deepEqual(result.low.filter(Boolean),seq(6));
});
test('上海时间收盘前仅末根暂定，缩小时只保留九', () => {
  for (const date of ['2026-12-23','20261223','12-23','1223']) {
    const p=series(9);
    p.at(-1).date=date;
    assert.equal(kNineDisplay(p,new Date('2026-12-23T06:59:59Z')).pending,true);
    assert.equal(kNineDisplay(p,new Date('2026-12-23T07:00:00Z')).pending,false);
  }
  assert.equal(kNineLabel(9,true,true,5),'9暂');
  assert.equal(kNineLabel(9,false,true,5),'9');
  assert.equal(kNineLabel(8,true,true,5),'');
  assert.equal(kNineLabel(8,true,true,10),'8暂');
});
