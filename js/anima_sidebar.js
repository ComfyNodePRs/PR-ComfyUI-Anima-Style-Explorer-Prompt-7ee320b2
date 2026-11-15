import { app } from "../../scripts/app.js";
import { api } from "../../scripts/api.js";

let sidebar = null;
let iframe = null;
let toastTimer = null;
let isDownloadingDb = false;
let lastCopiedArtist = "";
let lastActiveTemplate1Node = null;

function isSidebarOpen() {
    return Boolean(sidebar && sidebar.style.transform === "translateX(0%)");
}

function normalizeArtistTag(rawText) {
    const cleaned = String(rawText || "").trim().replace(/^@+/, "").trim();
    return cleaned ? `@${cleaned}` : "";
}

async function readCopiedArtist() {
    if (navigator.clipboard && typeof navigator.clipboard.readText === "function") {
        try {
            const clipboardText = await navigator.clipboard.readText();
            if (clipboardText && clipboardText.trim() !== "") {
                return clipboardText.trim();
            }
        } catch (err) {
            // 非 HTTPS 局域网环境或未授予剪贴板读取权限时，自动降级使用跨 iframe 同步的缓存值
        }
    }
    return lastCopiedArtist ? lastCopiedArtist.trim() : "";
}

function normalizeDroppedImageUrl(rawUrl) {
    const trimmed = String(rawUrl || "").trim();
    if (!trimmed) return "";
    if (trimmed.startsWith("data:image/")) {
        return trimmed;
    }
    if (trimmed.startsWith("//")) {
        return `https:${trimmed}`;
    }
    if (trimmed.startsWith("./images/")) {
        return `/anima_assets/${trimmed.slice(2)}`;
    }
    if (trimmed.startsWith("images/")) {
        return `/anima_assets/${trimmed}`;
    }
    if (trimmed.startsWith("/anima_assets/")) {
        return trimmed;
    }
    if (trimmed.startsWith("http://") || trimmed.startsWith("https://")) {
        return trimmed;
    }
    return "";
}

function blobToDataUrl(blob) {
    return new Promise((resolve, reject) => {
        const reader = new FileReader();
        reader.onload = () => resolve(String(reader.result || ""));
        reader.onerror = () => reject(reader.error || new Error("读取图片数据失败"));
        reader.readAsDataURL(blob);
    });
}

async function applyPayloadToImageNode(node, imageWidget, payload) {
    const oldVal = imageWidget.value;
    imageWidget.value = "⚡ 正在通过后端导入图片...";
    try {
        const response = await api.fetchApi("/anima/upload_url", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(payload),
        });
        const result = await response.json();

        if (result.name) {
            if (imageWidget.options && Array.isArray(imageWidget.options.values)) {
                if (!imageWidget.options.values.includes(result.name)) {
                    imageWidget.options.values.push(result.name);
                }
            }
            imageWidget.value = result.name;
            if (imageWidget.callback) {
                imageWidget.callback(result.name);
            }
            node.setSize(node.computeSize());
            app.graph.setDirtyCanvas(true, true);
            showToast("✅ 图片导入成功");
        } else {
            imageWidget.value = oldVal;
            showToast(`❌ ${result.error || "导入失败"}`);
        }
    } catch (err) {
        console.error(err);
        imageWidget.value = oldVal;
        showToast("❌ 无法连接到 ComfyUI 后端图片导入服务！");
    }
}

function findTargetImageNode() {
    const canvas = app.canvas;
    const graphNodes = (app.graph && app.graph._nodes) || [];
    const selectedMap = (canvas && canvas.selected_nodes) || {};
    const selectedList = Object.values(selectedMap);

    for (const node of selectedList) {
        if (node && node.widgets && node.widgets.some(w => w.name === "image")) {
            return node;
        }
    }
    const allImageNodes = graphNodes.filter(
        n => n && n.widgets && n.widgets.some(w => w.name === "image")
    );
    if (allImageNodes.length === 1) {
        return allImageNodes[0];
    }
    return null;
}

function showToast(message) {
    let toast = document.getElementById("anima-toast");
    if (!toast) {
        toast = document.createElement("div");
        toast.id = "anima-toast";
        toast.style.cssText =
            "position: fixed; bottom: 20px; right: 440px; background: rgba(37, 99, 235, 0.95); color: #fff; padding: 10px 18px; border-radius: 6px; z-index: 100000; transition: opacity 0.3s, transform 0.3s; font-size: 13px; font-weight: 500; box-shadow: 0 4px 12px rgba(0,0,0,0.3); transform: translateY(0); pointer-events: none;";
        document.body.appendChild(toast);
    }
    toast.innerText = message;
    toast.style.opacity = "1";
    if (toastTimer) {
        clearTimeout(toastTimer);
    }
    toastTimer = setTimeout(() => {
        toast.style.opacity = "0";
        toastTimer = null;
    }, 2300);
}

function createAnimaSidebar() {
    if (sidebar) return;

    sidebar = document.createElement("div");
    sidebar.id = "anima-style-explorer-sidebar";
    sidebar.style.position = "fixed";
    sidebar.style.right = "0";
    sidebar.style.top = "0";
    sidebar.style.width = "420px";
    sidebar.style.height = "100%";
    sidebar.style.zIndex = "9999";
    sidebar.style.background = "#1c1c1f";
    sidebar.style.boxShadow = "-5px 0 25px rgba(0,0,0,0.6)";
    sidebar.style.transition = "transform 0.25s ease-in-out";
    sidebar.style.transform = "translateX(100%)";
    sidebar.style.display = "flex";
    sidebar.style.flexDirection = "column";
    sidebar.style.borderLeft = "2px solid #3f3f46";

    const header = document.createElement("div");
    header.style.display = "flex";
    header.style.justifyContent = "space-between";
    header.style.alignItems = "center";
    header.style.padding = "10px 15px";
    header.style.background = "#27272a";
    header.style.borderBottom = "1px solid #3f3f46";
    header.style.color = "#ffffff";
    header.style.fontSize = "13px";
    header.style.fontWeight = "bold";
    header.innerText = "Anima Style Explorer (离线版)";

    const closeBtn = document.createElement("button");
    closeBtn.id = "anima-sidebar-close-btn";
    closeBtn.innerText = "✕";
    closeBtn.style.background = "none";
    closeBtn.style.border = "none";
    closeBtn.style.color = "#a1a1aa";
    closeBtn.style.cursor = "pointer";
    closeBtn.onclick = () => {
        sidebar.style.transform = "translateX(100%)";
    };
    header.appendChild(closeBtn);
    sidebar.appendChild(header);

    const searchPanel = document.createElement("div");
    searchPanel.style.display = "flex";
    searchPanel.style.flexDirection = "column";
    searchPanel.style.gap = "8px";
    searchPanel.style.padding = "10px 15px";
    searchPanel.style.background = "#141416";
    searchPanel.style.borderBottom = "2px solid #27272a";

    const inputLabel = document.createElement("label");
    inputLabel.innerText = "📋 智能流控制器 (点击上方原作者图片可激活复制)";
    inputLabel.style.color = "#a1a1aa";
    inputLabel.style.fontSize = "11px";
    searchPanel.appendChild(inputLabel);

    const btnContainer = document.createElement("div");
    btnContainer.style.display = "flex";
    btnContainer.style.gap = "10px";

    async function performSmartSearch(targetSite) {
        const copiedText = await readCopiedArtist();
        let searchUrl =
            targetSite === "dobooru" ? "https://danbooru.donmai.us/" : "https://e-hentai.org/";
        if (copiedText && copiedText.trim() !== "") {
            const baseCleanName = copiedText.replace(/^@+/, "").replace(/\\/g, "").trim();
            if (targetSite === "dobooru") {
                const cleanNameDB = baseCleanName.replace(/\s+/g, "_");
                searchUrl = `https://danbooru.donmai.us/posts?tags=${encodeURIComponent(cleanNameDB)}`;
            } else {
                searchUrl = `https://e-hentai.org/?f_search=${encodeURIComponent(baseCleanName)}`;
            }
        }

        const screenWidth = window.screen.availWidth;
        const screenHeight = window.screen.availHeight;
        const winWidth = Math.floor(screenWidth * 0.35);
        const winHeight = screenHeight;
        const left = screenWidth - winWidth;
        const top = 0;

        const windowFeatures = `width=${winWidth},height=${winHeight},left=${left},top=${top},resizable=yes,scrollbars=yes,location=yes,status=yes`;
        window.Danbooru_E_Hentai_SplitWindow = window.open(
            searchUrl,
            "Danbooru_E_Hentai_SplitWindow",
            windowFeatures
        );
    }

    const btnDobooru = document.createElement("button");
    btnDobooru.innerHTML = "🔍 Danbooru 搜索";
    btnDobooru.style.cssText =
        "flex: 1; background: #2563eb; color: #ffffff; border: none; padding: 6px 0; border-radius: 4px; cursor: pointer; font-size: 12px;";
    btnDobooru.onclick = () => performSmartSearch("dobooru");

    const btnEHentai = document.createElement("button");
    btnEHentai.innerHTML = "🔍 E-Hentai 搜索";
    btnEHentai.style.cssText =
        "flex: 1; background: #059669; color: #ffffff; border: none; padding: 6px 0; border-radius: 4px; cursor: pointer; font-size: 12px;";
    btnEHentai.onclick = () => performSmartSearch("e-hentai");

    btnContainer.appendChild(btnDobooru);
    btnContainer.appendChild(btnEHentai);
    searchPanel.appendChild(btnContainer);

    const btnFillNode = document.createElement("button");
    btnFillNode.innerHTML = "✍️ 将已复制画师自动填入选中节点";
    btnFillNode.style.cssText =
        "width: 100%; background: #eab308; color: #1c1c1f; border: none; padding: 7px 0; border-radius: 4px; cursor: pointer; font-weight: bold; font-size: 12px; margin-top: 2px; transition: background 0.2s;";
    btnFillNode.onmouseenter = () => (btnFillNode.style.background = "#ca8a04");
    btnFillNode.onmouseleave = () => (btnFillNode.style.background = "#eab308");
    btnFillNode.onclick = async () => {
        const rawCopied = await readCopiedArtist();
        const normalizedArtist = normalizeArtistTag(rawCopied);
        if (!normalizedArtist) {
            showToast("⚠️ 剪贴板里空空如也，请先点击下方的风格图片！");
            return;
        }

        const canvas = app.canvas;
        const graphNodes = (app.graph && app.graph._nodes) || [];
        let targetNode = null;

        const selectedMap = (canvas && canvas.selected_nodes) || {};
        const selectedList = Object.values(selectedMap);

        for (const node of selectedList) {
            if (node && (node.comfyClass === "Anima2BPromptTemplate1" || node.type === "Anima2BPromptTemplate1")) {
                targetNode = node;
                lastActiveTemplate1Node = node;
                break;
            }
        }

        if (!targetNode) {
            if (selectedList.length === 0) {
                if (lastActiveTemplate1Node && graphNodes.includes(lastActiveTemplate1Node)) {
                    targetNode = lastActiveTemplate1Node;
                } else {
                    const allTemplate1Nodes = graphNodes.filter(
                        n => n && (n.comfyClass === "Anima2BPromptTemplate1" || n.type === "Anima2BPromptTemplate1")
                    );
                    if (allTemplate1Nodes.length === 1) {
                        targetNode = allTemplate1Nodes[0];
                        lastActiveTemplate1Node = targetNode;
                    }
                }

                if (!targetNode) {
                    showToast("⚠️ 请先在画布上鼠标点击选中你的 Anima 节点！");
                    return;
                }
            } else {
                showToast("⚠️ 当前选中的节点不是 Anima 提示词模板 1 节点！");
                return;
            }
        }

        let isFilled = false;
        for (let i = 1; i <= 10; i++) {
            const widget = targetNode.widgets && targetNode.widgets.find(w => w.name === `artist_${i}`);
            if (widget && (!widget.value || widget.value.trim() === "" || widget.value === "0")) {
                widget.value = normalizedArtist;
                if (widget.callback) widget.callback(widget.value);
                isFilled = true;
                showToast(`✨ 成功填入槽位 artist_${i}: ${widget.value}`);
                break;
            }
        }
        if (!isFilled) {
            const widget = targetNode.widgets && targetNode.widgets.find(w => w.name === "artist_1");
            if (widget) {
                widget.value = normalizedArtist;
                if (widget.callback) widget.callback(widget.value);
                showToast(`🔥 槽位已满，已强行覆盖 artist_1: ${widget.value}`);
            }
        }
        if (canvas) {
            canvas.draw(true, true);
        }
    };
    searchPanel.appendChild(btnFillNode);

    const btnPasteImage = document.createElement("button");
    btnPasteImage.innerHTML = "🖼️ 将已复制图片填入 LoadImage 节点 (防 403)";
    btnPasteImage.style.cssText =
        "width: 100%; background: #8b5cf6; color: #ffffff; border: none; padding: 7px 0; border-radius: 4px; cursor: pointer; font-weight: bold; font-size: 12px; margin-top: 2px; transition: background 0.2s;";
    btnPasteImage.onmouseenter = () => (btnPasteImage.style.background = "#7c3aed");
    btnPasteImage.onmouseleave = () => (btnPasteImage.style.background = "#8b5cf6");
    btnPasteImage.onclick = async () => {
        const targetNode = findTargetImageNode();
        if (!targetNode) {
            showToast("⚠️ 请先在画布上选中一个 LoadImage（加载图像）节点！");
            return;
        }
        const imageWidget = targetNode.widgets.find(w => w.name === "image");
        if (!imageWidget) return;

        if (!navigator.clipboard || typeof navigator.clipboard.read !== "function") {
            showToast("❌ 当前浏览器环境不支持直接读取剪贴板图片");
            return;
        }

        try {
            const items = await navigator.clipboard.read();
            for (const item of items) {
                const imgType = item.types.find(t => t.startsWith("image/"));
                if (imgType) {
                    const blob = await item.getType(imgType);
                    const ext = imgType.split("/")[1] || "png";
                    const dataUrl = await blobToDataUrl(blob);
                    await applyPayloadToImageNode(targetNode, imageWidget, {
                        base64_data: dataUrl,
                        filename: `anima_clipboard_${Date.now()}.${ext}`,
                    });
                    return;
                }
            }
            showToast("⚠️ 剪贴板中没有图片！请先在 Danbooru/网页图片上右键选择「复制图片」");
        } catch (err) {
            console.error(err);
            showToast("❌ 读取剪贴板图片失败，请确认浏览器已授予剪贴板权限");
        }
    };
    searchPanel.appendChild(btnPasteImage);
    sidebar.appendChild(searchPanel);

    // 100% 本地运行：直接访问后端静态挂载路径
    iframe = document.createElement("iframe");
    iframe.src = "/anima_assets/index.html";
    iframe.setAttribute("allow", "clipboard-read; clipboard-write");
    iframe.style.width = "100%";
    iframe.style.height = "calc(100% - 172px)";
    iframe.style.border = "none";
    iframe.style.background = "#ffffff";

    // 当鼠标在风格库 iframe 内部移动到最右侧边缘时，同样唤醒被遮挡的 Danbooru/E-Hentai 窗口
    iframe.addEventListener("load", () => {
        try {
            const win = iframe.contentWindow;
            if (!win) return;
            win.addEventListener(
                "mousemove",
                (e) => {
                    if (e.clientX >= win.innerWidth - 30) {
                        tryWakeupSplitWindow();
                    }
                },
                { passive: true }
            );
        } catch (err) {
            // 忽略跨域或早期未就绪错误
        }
    });

    sidebar.appendChild(iframe);

    // 侧边栏最右侧 6px 透明唤醒感应条（属于父窗口 DOM，解决 iframe 吞噬鼠标事件导致无法唤醒外部弹窗的问题，且不遮挡滚动条与关闭按钮）
    const edgeSensor = document.createElement("div");
    edgeSensor.id = "anima-right-edge-sensor";
    edgeSensor.style.cssText =
        "position: absolute; top: 44px; right: 0; width: 6px; height: calc(100% - 44px); z-index: 10000; background: transparent;";
    edgeSensor.addEventListener("mouseenter", () => tryWakeupSplitWindow(), { passive: true });
    edgeSensor.addEventListener("mousemove", () => tryWakeupSplitWindow(), { passive: true });
    sidebar.appendChild(edgeSensor);

    document.body.appendChild(sidebar);
}

let lastWakeupTime = 0;
function tryWakeupSplitWindow() {
    const now = Date.now();
    if (now - lastWakeupTime < 150) return;
    lastWakeupTime = now;

    if (
        window.Danbooru_E_Hentai_SplitWindow &&
        !window.Danbooru_E_Hentai_SplitWindow.closed
    ) {
        try {
            window.Danbooru_E_Hentai_SplitWindow.focus();
        } catch (err) {
            // 忽略浏览器焦点限制异常
        }
    }
}

// 打开前自动校验离线图库，不存在则提醒一键下载（带防重入锁）
async function showAnimaSidebar() {
    if (isDownloadingDb) {
        showToast("⏳ 离线图库正在后台下载解压中，请稍候...");
        return;
    }

    try {
        const res = await api.fetchApi("/anima/check_db");
        const status = await res.json();

        if (!status.ready) {
            const confirmDownload = window.confirm(
                "【Anima 2B Style Explorer 风格图库】\n\n" +
                    "检测到本地尚未安装全量风格图库（大小约 1.0 GB，包含 40,000+ 画师缩略图与索引）。\n\n" +
                    "是否立即自动从镜像端下载离线包并解压到节点目录？\n" +
                    "（下载完成后将实现 100% 离线运行）"
            );

            if (confirmDownload) {
                isDownloadingDb = true;
                showToast("⏳ 后台已开始下载并自动解压图库数据，请稍候...");
                try {
                    const dlRes = await api.fetchApi("/anima/download_db", { method: "POST" });
                    const dlData = await dlRes.json();

                    if (dlData.success) {
                        showToast("🎉 离线图库安装完毕！正在为您打开风格浏览器...");
                    } else {
                        alert(
                            "❌ 图库下载失败，请手动下载离线包并解压至 style_db 目录。\n错误信息: " +
                                dlData.error
                        );
                        return;
                    }
                } finally {
                    isDownloadingDb = false;
                }
            } else {
                return;
            }
        }

        createAnimaSidebar();
        if (iframe && !iframe.getAttribute("src")) {
            iframe.src = "/anima_assets/index.html";
        }
        sidebar.style.transform = "translateX(0%)";
    } catch (err) {
        console.error(err);
        showToast("❌ 无法连接到 ComfyUI 图库挂载服务！");
    }
}

app.registerExtension({
    name: "Comfy.AnimaSidebarPlus",

    async setup() {
        window.addEventListener("message", (event) => {
            if (iframe && iframe.contentWindow && event.source && event.source !== iframe.contentWindow) {
                return;
            }
            const data = event.data;
            if (!data) return;
            if (data.type === "ANIMA_ARTIST_COPIED" && typeof data.artist === "string") {
                const normalized = normalizeArtistTag(data.artist);
                if (normalized) {
                    lastCopiedArtist = normalized;
                }
            } else if (data.type === "ANIMA_EDGE_WAKEUP") {
                tryWakeupSplitWindow();
            }
        });

        window.addEventListener(
            "mousemove",
            (e) => {
                // 仅避开右上角关闭按钮本身，确保即使风格库打开时鼠标移至屏幕最右侧也能正常唤出 Danbooru/E-Hentai 窗口
                if (e.target && e.target.id === "anima-sidebar-close-btn") {
                    return;
                }
                if (e.clientX >= window.innerWidth - 30) {
                    tryWakeupSplitWindow();
                }
            },
            { passive: true }
        );

        window.addEventListener(
            "drop",
            async (event) => {
                if (!event.dataTransfer) return;

                const canvas = app.canvas;
                const graph = app.graph || (canvas && canvas.graph);
                if (!canvas || !graph) return;

                const pos = canvas.convertEventToCanvasOffset({
                    clientX: event.clientX,
                    clientY: event.clientY,
                });
                let node = null;
                if (typeof graph.getNodeOnPos === "function") {
                    node = graph.getNodeOnPos(pos[0], pos[1], canvas.visible_nodes);
                } else if (typeof canvas.getNodeOnPos === "function") {
                    node = canvas.getNodeOnPos(pos[0], pos[1]);
                }
                if (!node && typeof graph.getNodeById === "function") {
                    const vueNodeEl = event.target?.closest?.("[data-node-id]");
                    if (vueNodeEl && vueNodeEl.dataset.nodeId) {
                        node =
                            graph.getNodeById(Number(vueNodeEl.dataset.nodeId)) ||
                            graph.getNodeById(vueNodeEl.dataset.nodeId);
                    }
                }

                if (!node?.widgets) return;
                const imageWidget = node.widgets.find(w => w.name === "image");
                if (!imageWidget) return;

                // 优先级 1：若浏览器在拖拽事件中直接附带了图片文件对象（如本地文件或浏览器缓存文件），直接转 Base64 上传，100% 避开 403
                if (event.dataTransfer.files && event.dataTransfer.files.length > 0) {
                    const file = event.dataTransfer.files[0];
                    if (
                        file &&
                        ((file.type && file.type.startsWith("image/")) ||
                            /\.(png|jpe?g|webp|gif|bmp|tiff?|avif|heic|ico|jxl|tga|ppm)$/i.test(file.name || ""))
                    ) {
                        event.preventDefault();
                        event.stopPropagation();
                        try {
                            const dataUrl = await blobToDataUrl(file);
                            await applyPayloadToImageNode(node, imageWidget, {
                                base64_data: dataUrl,
                                filename: file.name || `anima_drop_${Date.now()}.png`,
                            });
                            return;
                        } catch (e) {
                            console.warn("[Anima] 读取拖拽文件失败，降级使用 URL 导入:", e);
                        }
                    }
                }

                let url = "";
                const html = event.dataTransfer.getData("text/html");
                // 优先级 2：从 text/html 的 <img> 或 <source> 标签提取真实图片地址（防止抓取到 <a href> 帖子详情网页导致 403）
                if (html) {
                    const imgMatch =
                        html.match(/<img[^>]*?\bsrc=["']([^"']+)["']/i) ||
                        html.match(/<source[^>]*?\bsrcset=["']([^"',\s]+)/i) ||
                        html.match(/\bsrc=["']([^"']+)["']/i);
                    if (imgMatch && imgMatch[1]) {
                        const rawSrc = imgMatch[1].replace(/&amp;/gi, "&");
                        url = normalizeDroppedImageUrl(rawSrc);
                    }
                }

                if (!url) {
                    const rawPlain =
                        event.dataTransfer.getData("text/uri-list") ||
                        event.dataTransfer.getData("text/plain");
                    if (rawPlain) {
                        const firstLine = rawPlain
                            .split(/\r?\n/)
                            .map(line => line.trim())
                            .find(line => line && !line.startsWith("#"));
                        url = normalizeDroppedImageUrl(firstLine || rawPlain);
                    }
                }

                if (!url) return;

                event.preventDefault();
                event.stopPropagation();

                // 优先级 3：对于外网图片 URL，优先尝试由当前浏览器直接从缓存拉取 Blob 并转 Base64 上传
                if ((url.startsWith("http://") || url.startsWith("https://")) && !url.includes("/anima_assets/")) {
                    try {
                        const browserResp = await fetch(url, {
                            mode: "cors",
                            credentials: "omit",
                            cache: "force-cache",
                        });
                        if (browserResp.ok) {
                            const blob = await browserResp.blob();
                            if (blob && blob.size > 0 && (!blob.type || blob.type.startsWith("image/"))) {
                                const dataUrl = await blobToDataUrl(blob);
                                const urlPath = new URL(url).pathname;
                                const fname = urlPath.split("/").pop() || `anima_fetch_${Date.now()}.png`;
                                await applyPayloadToImageNode(node, imageWidget, {
                                    base64_data: dataUrl,
                                    filename: fname,
                                });
                                return;
                            }
                        }
                    } catch (e) {
                        // 跨域受限时自动交由后端下载
                    }
                }

                // 优先级 4：交由 Python 后端路由下载
                await applyPayloadToImageNode(node, imageWidget, { url });
            },
            true
        );
    },

    async nodeCreated(node) {
        if (node.comfyClass === "Anima2BPromptTemplate1") {
            const origOnSelected = node.onSelected;
            node.onSelected = function () {
                lastActiveTemplate1Node = this;
                if (origOnSelected) origOnSelected.apply(this, arguments);
            };

            const origOnRemoved = node.onRemoved;
            node.onRemoved = function () {
                if (lastActiveTemplate1Node === this) {
                    lastActiveTemplate1Node = null;
                }
                if (origOnRemoved) origOnRemoved.apply(this, arguments);
            };

            const btnWidget = node.addWidget(
                "button",
                "🌐 打开风格浏览器 (Anima Explorer)",
                null,
                () => {
                    lastActiveTemplate1Node = node;
                    showAnimaSidebar();
                }
            );
            if (btnWidget) {
                btnWidget.serialize = false;
            }
        }
    },
});
