import { app } from "../../scripts/app.js";

// 辅助函数：判断节点坐标是否落在指定 Group 矩形范围内
function isNodeInsideGroup(node, group) {
    if (!node || !node.pos || !group || !group.pos || !group.size) return false;
    const x = node.pos[0];
    const y = node.pos[1];
    return (
        x >= group.pos[0] &&
        x <= group.pos[0] + group.size[0] &&
        y >= group.pos[1] &&
        y <= group.pos[1] + group.size[1]
    );
}

// 辅助函数：根据节点位置精准找出其所在的最内层 Group（支持嵌套组，优先匹配面积最小的组）
function getGroupOfNode(node) {
    if (!node || !node.graph) return null;
    const groups = node.graph._groups || [];
    let bestGroup = null;
    let minArea = Infinity;

    for (const group of groups) {
        if (isNodeInsideGroup(node, group)) {
            const area = (group.size[0] || 0) * (group.size[1] || 0);
            if (area < minArea) {
                minArea = area;
                bestGroup = group;
            }
        }
    }
    return bestGroup;
}

// 辅助函数：控制目标 Group 内部归属节点的启用/Bypass 状态
function setGroupBypassState(graph, group, bypass) {
    if (!group || !graph || !graph._nodes) return;
    for (const node of graph._nodes) {
        if (!node || node.type === "AnimaDynamicGroupSwitch") continue; // 跳过自身
        if (getGroupOfNode(node) === group) {
            // mode 0 = Active (开启), mode 4 = Bypass (变灰关闭)
            node.mode = bypass ? 4 : 0;
        }
    }
}

app.registerExtension({
    name: "Anima.AnimaDynamicGroupSwitch",
    async beforeRegisterNodeDef(nodeType, nodeData, app) {
        if (nodeData.name === "AnimaDynamicGroupSwitch") {
            const onNodeCreated = nodeType.prototype.onNodeCreated;
            nodeType.prototype.onNodeCreated = function () {
                if (onNodeCreated) onNodeCreated.apply(this, arguments);
                this._animaConnTimer = null;
                this._animaConfigTimer = null;
                this._animaLastOptionsSig = "";
                this.updateGroupLabels(true);
            };

            // 核心刷新：更新插槽名称与原生选择框选项
            nodeType.prototype.updateGroupLabels = function (forceResize = false) {
                if (!this.inputs || !this.graph) return;
                const comboOptions = [];
                let hasChanges = false;

                for (let i = 0; i < this.inputs.length; i++) {
                    const inputSlot = this.inputs[i];
                    const inputName = `text_${i + 1}`;
                    inputSlot.name = inputName;

                    let groupName = "Unconnected";
                    if (inputSlot.link !== null && inputSlot.link !== undefined) {
                        const link = this.graph.links && this.graph.links[inputSlot.link];
                        if (link) {
                            const originNode = this.graph.getNodeById(link.origin_id);
                            const group = getGroupOfNode(originNode);
                            if (group) {
                                groupName = group.title || "Untitled Group";
                            }
                        }
                    }

                    const newLabel = `${inputName} [${groupName}]`;
                    if (inputSlot.label !== newLabel) {
                        inputSlot.label = newLabel;
                        hasChanges = true;
                    }
                    comboOptions.push(`${i + 1}: ${groupName}`);
                }

                const optionsSig = comboOptions.join("|");
                if (this._animaLastOptionsSig !== optionsSig) {
                    this._animaLastOptionsSig = optionsSig;
                    hasChanges = true;
                }

                // 更新原生选择框的下拉列表值，并在分组改名时优先按槽位索引保留选中项
                const switchWidget = this.widgets && this.widgets.find(w => w.name === "active_style");
                if (switchWidget) {
                    switchWidget.options.values = comboOptions;
                    if (!comboOptions.includes(switchWidget.value)) {
                        const prevIdx = parseInt(String(switchWidget.value || "").split(":")[0], 10);
                        if (!isNaN(prevIdx) && prevIdx >= 1 && prevIdx <= comboOptions.length) {
                            switchWidget.value = comboOptions[prevIdx - 1];
                        } else {
                            switchWidget.value = comboOptions[0] || "";
                        }
                        hasChanges = true;
                    }
                }

                if (forceResize || hasChanges) {
                    this.setSize(this.computeSize());
                    this.setDirtyCanvas(true, true);
                }
            };

            // 一键执行组的亮起/变灰控制（分两阶段执行，防止同一分组连接多个插槽时激活状态被覆盖）
            nodeType.prototype.applyGroupBypassLogic = function (selectedValue) {
                if (!this.graph || !this.inputs || !selectedValue) return;
                const activeIdx = parseInt(String(selectedValue).split(":")[0], 10);
                if (isNaN(activeIdx)) return;

                const bypassGroups = new Set();
                const activeGroups = new Set();

                for (let i = 0; i < this.inputs.length; i++) {
                    const inputSlot = this.inputs[i];
                    if (inputSlot.link !== null && inputSlot.link !== undefined) {
                        const link = this.graph.links && this.graph.links[inputSlot.link];
                        if (link) {
                            const originNode = this.graph.getNodeById(link.origin_id);
                            const group = getGroupOfNode(originNode);
                            if (group) {
                                if (i + 1 === activeIdx) {
                                    activeGroups.add(group);
                                } else {
                                    bypassGroups.add(group);
                                }
                            }
                        }
                    }
                }

                // 第一阶段：将所有非激活槽位关联的 Group 设为 Bypass (mode = 4)
                for (const group of bypassGroups) {
                    setGroupBypassState(this.graph, group, true);
                }

                // 第二阶段：将激活槽位关联的 Group 设为 Active (mode = 0)，确保多插槽连同组时保持开启
                for (const group of activeGroups) {
                    setGroupBypassState(this.graph, group, false);
                }

                this.setDirtyCanvas(true, true);
            };

            // 鼠标悬停或按下时轻量同步分组标签，确保画布上分组改名或移动节点后下拉框立即反映最新名称
            const onMouseEnter = nodeType.prototype.onMouseEnter;
            nodeType.prototype.onMouseEnter = function () {
                if (onMouseEnter) onMouseEnter.apply(this, arguments);
                this.updateGroupLabels(false);
            };

            const onMouseDown = nodeType.prototype.onMouseDown;
            nodeType.prototype.onMouseDown = function () {
                this.updateGroupLabels(false);
                if (onMouseDown) return onMouseDown.apply(this, arguments);
            };

            // 监听连线变动（带防抖与定时器清理）
            const onConnectionsChange = nodeType.prototype.onConnectionsChange;
            nodeType.prototype.onConnectionsChange = function () {
                if (onConnectionsChange) onConnectionsChange.apply(this, arguments);
                if (this._animaConnTimer) clearTimeout(this._animaConnTimer);
                this._animaConnTimer = setTimeout(() => {
                    this._animaConnTimer = null;
                    if (!this.graph) return;
                    this.updateGroupLabels();
                    const switchWidget = this.widgets && this.widgets.find(w => w.name === "active_style");
                    if (switchWidget) this.applyGroupBypassLogic(switchWidget.value);
                }, 50);
            };

            // 工作流初次加载完毕时强制刷新
            const onConfigure = nodeType.prototype.onConfigure;
            nodeType.prototype.onConfigure = function () {
                if (onConfigure) onConfigure.apply(this, arguments);
                if (this._animaConfigTimer) clearTimeout(this._animaConfigTimer);
                this._animaConfigTimer = setTimeout(() => {
                    this._animaConfigTimer = null;
                    if (!this.graph) return;
                    this.updateGroupLabels();
                    const switchWidget = this.widgets && this.widgets.find(w => w.name === "active_style");
                    if (switchWidget) this.applyGroupBypassLogic(switchWidget.value);
                }, 150);
            };

            // 用户点击下拉菜单切换选项时激活
            const onWidgetChanged = nodeType.prototype.onWidgetChanged;
            nodeType.prototype.onWidgetChanged = function (name, value) {
                if (onWidgetChanged) onWidgetChanged.apply(this, arguments);
                if (name === "active_style") {
                    this.applyGroupBypassLogic(value);
                }
            };

            // 节点销毁时清理挂起的定时器，防止内存泄漏
            const onRemoved = nodeType.prototype.onRemoved;
            nodeType.prototype.onRemoved = function () {
                if (this._animaConnTimer) {
                    clearTimeout(this._animaConnTimer);
                    this._animaConnTimer = null;
                }
                if (this._animaConfigTimer) {
                    clearTimeout(this._animaConfigTimer);
                    this._animaConfigTimer = null;
                }
                if (onRemoved) onRemoved.apply(this, arguments);
            };
        }
    }
});
