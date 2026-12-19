/** 极简 Markdown → HTML：代码块、标题、列表、粗体、行内代码、引用角标 */

const esc = (s) => s.replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')

export function renderMarkdown(src) {
  const blocks = src.split(/```/)
  let html = ''

  blocks.forEach((block, i) => {
    // 奇数段是代码块
    if (i % 2 === 1) {
      const code = esc(block.replace(/^\w+\n/, ''))
      html += `<pre><code>${code}</code><button class="cp" data-copy>复制</button></pre>`
      return
    }

    let text = esc(block)
      .replace(/^#{1,4}\s+(.*)$/gm, '<h3>$1</h3>')
      .replace(/^\s*[-*]\s+(.*)$/gm, '<li>$1</li>')
      .replace(/^\s*\d+\.\s+(.*)$/gm, '<li>$1</li>')
      .replace(/(<li>[\s\S]*?<\/li>)(?!\s*<li>)/g, '<ul>$1</ul>')
      .replace(/`([^`]+)`/g, '<code>$1</code>')
      .replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>')
      // [1] → 可点击的引用角标
      .replace(/\[(\d{1,2})\]/g, '<span class="cite" data-n="$1">$1</span>')

    text.split(/\n{2,}/).forEach((p) => {
      p = p.trim()
      if (!p) return
      // 模型常把 [2] 单独放一行，这种情况并回上一段，避免角标孤立成行
      if (/^(<span class="cite"[^>]*>\d+<\/span>\s*)+$/.test(p) && html) {
        html = html.replace(/<\/p>$/, ' ' + p + '</p>')
        return
      }
      if (/^<(h3|ul|pre)/.test(p) || /<\/li>$/.test(p)) html += p
      else html += '<p>' + p.replace(/\n/g, '<br>') + '</p>'
    })
  })

  return html
}
