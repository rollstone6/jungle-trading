# Jungle 交易台交互检查清单

2026-12-29 核对 · 第 1 版 · 维护位置 `docs/ui-checklist.md`

以 [WCAG 2.2 正式建议](https://www.w3.org/TR/WCAG22/) 的 A、AA 要求为无障碍基线。[WCAG 3](https://www.w3.org/WAI/standards-guidelines/wcag/wcag3-intro/) 仍在起草。键盘操作参照 WAI-ARIA APG，反馈和防错参照 Nielsen 与 GOV.UK。产品约定列出了本工作台采用的具体做法。这份清单用于逐页回归，不能单独证明全站达到某一合规等级。

## 16 项检查

| 编号 | 原则与依据 | 交易台验收动作 |
| --- | --- | --- |
| 01 | [位置与一致导航](https://www.w3.org/TR/WCAG22/#consistent-navigation) | 从登录进入每个允许的页面，核对标题、当前页、子栏目、返回路径。用 Tab 跳过重复导航，切换后当前项在视口内。 |
| 02 | [减少记忆负担](https://www.nngroup.com/articles/ten-usability-heuristics/) | 先看主要任务与结论，再展开依据。按钮写明动作，对象、单位和筛选条件可辨，图标有可读名称。 |
| 03 | [窄屏重排](https://www.w3.org/WAI/WCAG22/Understanding/reflow.html)与[点击目标](https://www.w3.org/WAI/WCAG22/Understanding/target-size-minimum.html) | 320 CSS 像素宽度下正文不横溢，二维表格在局部滚动。检查 200% 文本放大、横竖屏和触摸。目标基准 24×24 CSS 像素，按标准允许间距等例外。项目优先给常用移动按钮留 44 像素高度。 |
| 04 | [对比度](https://www.w3.org/WAI/WCAG22/Understanding/contrast-minimum.html)与[颜色之外的线索](https://www.w3.org/TR/WCAG22/#use-of-color) | 浅色、深色和自动模式查看正文、次要文字、涨跌、警告、选中状态。普通文字至少 4.5∶1，大字及必要控件边界至少 3∶1。涨跌和选择同时有符号、文字或形状。 |
| 05 | [键盘与焦点](https://www.w3.org/WAI/WCAG22/Understanding/focus-not-obscured-minimum.html) | 只用 Tab、Shift+Tab、Enter、空格完成操作。焦点有清楚轮廓，顺序连贯，不被吸顶栏完全遮挡，拖动与悬停操作有可用替代。 |
| 06 | [标签页](https://www.w3.org/WAI/ARIA/apg/patterns/tabs/)和[模态窗口](https://www.w3.org/WAI/ARIA/apg/patterns/dialog-modal/) | 成组标签用方向键、Home、End 移动，手动激活以免移动就触发耗时请求。弹窗有标题，焦点进入并留在窗内，Escape 可关闭并回到合理位置。普通导航链接保留原生行为。 |
| 07 | [表单纠错](https://design-system.service.gov.uk/components/error-summary/)与[可访问认证](https://www.w3.org/WAI/WCAG22/Understanding/accessible-authentication-minimum.html) | 输入前看见标签、格式、范围。测试空值、零值、粘贴、自动填充和错误提交。错误可定位，保留非敏感输入，密码与邀请码不回填。 |
| 08 | [防止误操作](https://www.w3.org/TR/WCAG22/#error-prevention-legal-financial-data)与[危险按钮](https://design-system.service.gov.uk/components/button/) | 删除、撤销、禁用等动作可核对对象和后果，能取消。双击、回车和返回页面不会误提交，批量或长耗时任务有明确入口和范围。 |
| 09 | [系统状态可见](https://www.nngroup.com/articles/ten-usability-heuristics/)与[非打断反馈](https://www.w3.org/WAI/WCAG22/Understanding/status-messages.html) | 节流网络后观察等待、进度、成功和失败。忙碌范围与操作相符，不抢焦点，关键变化可由辅助技术获知。 |
| 10 | [识别并恢复错误](https://www.w3.org/TR/WCAG22/#error-identification) | 分别测试初始无数据、筛选无结果、数据不足和接口异常。说明差异，提供可执行的修正、清除或重试操作。 |
| 11 | [用户控制与自由](https://www.nngroup.com/articles/ten-usability-heuristics/) | 快速切换股票、分组、日期和策略，延迟旧请求的响应。页面与当前选择一致，刷新不会覆盖正在编辑的内容，返回后能继续操作。 |
| 12 | [表格与排序](https://www.w3.org/WAI/ARIA/apg/patterns/table/examples/sortable-table/) | 表格可识别列头，横向溢出时可聚焦、滚动并能看出还有内容。可排序项提供按钮或有标签的选项，方向和筛选结果数清楚。 |
| 13 | [复杂图表替代信息](https://www.w3.org/WAI/tutorials/images/complex/) | 关闭图表库或不用鼠标，仍能从摘要、明细或数据表了解对象、时间和关键值。图表有名称，缩放、切换指标及恢复视图可发现。 |
| 14 | [图表文字和来源](https://service-manual.ons.gov.uk/data-visualisation/guidance/chart-text) | 对照行情日、指标周期、更新时间、估算和确认口径。旧数据、降级源、缺值和零分开。回测核对区间、费用及到期样本。 |
| 15 | [交互与加载性能](https://web.dev/articles/vitals)及[减少动效](https://www.w3.org/WAI/WCAG22/Understanding/animation-from-interactions.html) | 首屏按需加载，切换不重复请求，异步内容避免大幅跳动。开启减少动态效果再检查。生产观察目标为移动与桌面各自第 75 百分位 LCP ≤ 2.5 秒、INP ≤ 200 毫秒、CLS ≤ 0.1。本地实验单列。 |
| 16 | 项目约定 · 角色和隐私 | 以游客、研究成员、管理员分别访问菜单和深链接。核对退出、邀请码和管理入口，只返回角色允许的数据。持仓清单继续隐藏金额、盈亏，禁止把口令、邀请码或持仓写入 URL、前端存储或测试报告。 |

## 如何维护

- 页面或功能变化时按 01 到 16 逐项复查，记录在[页面核验表](ui-audit.md)。一项可有多个模块证据。未适用的规则说明原因，未测的场景写清范围。
- 每次新增页面都要登记路由、角色、子面板、主要动作及失败路径。交互变化同时补充可复现的测试。更新规范时沿用原编号，新增项从 17 顺延，并更新核验表。
- 提交前检查最新 W3C 建议、APG 示例与所引用的设计系统。记录日期、测试环境、结果及待验证项。避免把本地复现或抽测描述为线上覆盖率。
