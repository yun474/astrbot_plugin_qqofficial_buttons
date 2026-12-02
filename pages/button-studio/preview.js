const MARKDOWN_INLINE = /!\[([^\]]*)\]\(([^\s)]+)\)|\[([^\]]+)\]\(([^\s)]+)\)|\*\*\*([^*]+)\*\*\*|\*\*([^*]+)\*\*|__([^_]+)__|~~([^~]+)~~|`([^`]+)`|(?<!\*)\*([^*\n]+)\*(?!\*)|(?<!_)_([^_\n]+)_(?!_)/;
const QQ_INLINE = /(?<qq>\{\{at\}\}|<qqbot-(?:cmd-input|cmd-enter|at-user|at-everyone)(?:\s+[\w-]+\s*=\s*(?:"[^"]*"|'[^']*'))*\s*\/>|<#[\w-]+>|<emoji:\d+>)/;
const INLINE = new RegExp(`${MARKDOWN_INLINE.source}|${QQ_INLINE.source}`, "g");

function decodeCommand(value) {
  try {
    return decodeURIComponent(value.replaceAll("+", " "));
  } catch {
    return value;
  }
}

function qqPreview(source) {
  const attrs = Object.fromEntries(Array.from(
    source.matchAll(/([\w-]+)\s*=\s*(?:"([^"]*)"|'([^']*)')/g),
    (match) => [match[1], match[2] ?? match[3]],
  ));
  const node = document.createElement("span");
  node.className = "qq-tag-preview";
  if (source.startsWith("<qqbot-cmd-")) {
    if (!attrs.text) return null;
    const text = decodeCommand(attrs.text);
    const input = source.startsWith("<qqbot-cmd-input");
    node.textContent = input && attrs.show ? decodeCommand(attrs.show) : text;
    node.title = `${input ? "填入输入框" : "直接发送"}：${text}${input && attrs.reference === "true" ? "（引用消息）" : ""}；仅预览，不执行指令`;
  } else if (source === "{{at}}") {
    node.textContent = "@触发者（预览）";
    node.title = "发送时自动获取 OpenID：通用菜单艾特发起菜单的人，事件菜单按事件艾特对应的人";
  } else if (source.startsWith("<qqbot-at-user")) {
    if (!attrs.id) return null;
    node.textContent = `@用户(${attrs.id})`;
    node.title = "艾特指定用户；实际昵称由 QQ 展示";
  } else if (source.startsWith("<qqbot-at-everyone")) {
    node.textContent = "@全体成员";
    node.title = "仅文字子频道可用，需要对应权限";
  } else if (source.startsWith("<#")) {
    node.textContent = `#子频道(${source.slice(2, -1)})`;
    node.title = "跳转当前频道内的子频道；仅预览";
  } else {
    node.textContent = `[表情 ${source.slice(7, -1)}]`;
    node.title = "QQ 系统表情占位，实际图案由 QQ 展示";
  }
  return node;
}

function safeUrl(value) {
  try {
    const url = new URL(value);
    return url.protocol === "https:" ? url.href : null;
  } catch {
    return null;
  }
}

// 素材链接和本机图片浏览器无法直接加载，预览里用占位标签代替。
function imagePlaceholder(value) {
  let text = "";
  if (value.startsWith("qqbot-media://")) text = "[素材库图片]";
  else if (value.startsWith("local://")) text = `[本机图片 ${value.slice(8)}]`;
  if (!text) return null;
  const node = document.createElement("span");
  node.className = "qq-tag-preview";
  node.textContent = text;
  node.title = "发送时由 QQ 显示实际图片";
  return node;
}

function inline(parent, source) {
  INLINE.lastIndex = 0;
  let from = 0;
  for (const match of source.matchAll(INLINE)) {
    if (match.index > from) parent.append(document.createTextNode(source.slice(from, match.index)));
    let node;
    if (match.groups?.qq !== undefined) {
      node = qqPreview(match.groups.qq);
    } else if (match[1] !== undefined) {
      const url = safeUrl(match[2]);
      const placeholder = imagePlaceholder(match[2]);
      if (placeholder) {
        node = placeholder;
      } else if (url) {
        node = document.createElement("img");
        node.src = url;
        node.alt = match[1].replace(/\s*#\d+px\s+#\d+px$/, "");
        const dimensions = match[1].match(/#(\d+)px\s+#(\d+)px$/);
        if (dimensions) {
          node.width = Number(dimensions[1]);
          node.height = Number(dimensions[2]);
          node.style.aspectRatio = `${node.width} / ${node.height}`;
        }
        node.loading = "lazy";
      }
    } else if (match[3] !== undefined) {
      const url = safeUrl(match[4]);
      if (url) {
        node = document.createElement("a");
        node.href = url;
        node.target = "_blank";
        node.rel = "noopener noreferrer";
        node.textContent = match[3];
      }
    } else {
      if (match[5] !== undefined || match[7] !== undefined) {
        node = document.createElement(match[5] !== undefined ? "strong" : "u");
        const inner = document.createElement(match[5] !== undefined ? "em" : "strong");
        inline(inner, match[5] ?? match[7]);
        node.append(inner);
      } else {
        const tag = match[6] !== undefined ? "strong"
          : match[8] !== undefined ? "del"
          : match[9] !== undefined ? "code" : "em";
        node = document.createElement(tag);
        if (tag === "code") node.textContent = match[9];
        else inline(node, match[6] ?? match[8] ?? match[10] ?? match[11]);
      }
    }
    parent.append(node ?? document.createTextNode(match[0]));
    from = match.index + match[0].length;
  }
  if (from < source.length) parent.append(document.createTextNode(source.slice(from)));
}

export function imageMarkdown(preset) {
  if (!preset.image_url) return "";
  const url = preset.image_url.replaceAll(")", "%29");
  return `![菜单图片 #${preset.image_width || 600}px #${preset.image_height || 300}px](${url})`;
}

export function commandMarkdown(type, text, show = "", reference = false) {
  if (!["input", "enter"].includes(type)) throw new Error("不支持的快捷指令类型。");
  if (!text.trim()) throw new Error("先填写指令内容。");
  if (text.length > 100 || show.length > 100) throw new Error("指令内容和显示文字最多 100 字。");
  const encoded = encodeURIComponent(text);
  if (type === "enter") return `<qqbot-cmd-enter text="${encoded}" />`;
  const label = show ? ` show="${encodeURIComponent(show)}"` : "";
  return `<qqbot-cmd-input text="${encoded}"${label} reference="${reference ? "true" : "false"}" />`;
}

export function renderMarkdown(container, preset) {
  container.replaceChildren();
  let source = preset.content || "请选择：";
  if (preset.image_url) {
    source += `\n\n${imageMarkdown(preset)}`;
  }
  let list = null;
  for (const rawLine of source.split(/\r?\n/)) {
    const line = rawLine.trim();
    if (!line) {
      list = null;
      continue;
    }
    const heading = line.match(/^(#{1,3})\s+(.+)$/);
    const bullet = line.match(/^[-*]\s+(.+)$/);
    const numbered = line.match(/^\d+\.\s+(.+)$/);
    let block;
    if (heading) {
      block = document.createElement(`h${heading[1].length}`);
      inline(block, heading[2]);
      list = null;
    } else if (bullet || numbered) {
      const tag = bullet ? "ul" : "ol";
      if (!list || list.tagName.toLowerCase() !== tag) {
        list = document.createElement(tag);
        container.append(list);
      }
      block = document.createElement("li");
      inline(block, (bullet || numbered)[1]);
      list.append(block);
      continue;
    } else if (line.startsWith("> ")) {
      block = document.createElement("blockquote");
      inline(block, line.slice(2));
      list = null;
    } else if (/^(\*{3,}|-{3,})$/.test(line)) {
      block = document.createElement("hr");
      list = null;
    } else {
      block = document.createElement("p");
      inline(block, line);
      list = null;
    }
    container.append(block);
  }
}
