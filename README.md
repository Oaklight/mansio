# MANSIO 架构页（docs_arch）

`index.html` 是唯一页面：现状与目标并列，mermaid 在浏览器里用 ELK 布局渲染。
直接用 `file://` 打开即可，或在目录里运行 `python3 -m http.server` 后访问。

## 检查

```bash
python3 check.py .
```

静态检查：

- 13 个图，每个都以 `%%{init: {"layout": "elk"}}%%` 选择 ELK；
- 四对现状/目标（01 包、03 Transport、04 契约、05 Admin）的节点集与边集完全一致；
- 图内不写行数。

浏览器检查（headless Chromium，1500px 与 400px 各一次）：

- 13/13 张图都生成 SVG，`data-mermaid-errors="0"`；
- ELK 实际加载（`data-elk="1"`）；
- 页面不横向滚动（`data-overflow="0"`）。

## 更新规则

- 先改“现状”列；目标列只在目标本身变化时改。
- 成对的图改一边就改另一边，保持节点 ID 与边相同。进度用 `landed` / `todo` 类标，
  不靠增删节点表达。
- 图里不写行数或文件大小，只写职责与边界；行数会漂，结构不会。
- mermaid 主题是 `base`，颜色取自页面 CSS 变量，所以浅色/深色切换会重新渲染。
- 改完运行 `python3 check.py .`，通过后再提交。
