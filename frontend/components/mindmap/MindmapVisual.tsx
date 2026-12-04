'use client';

import React, { useEffect, useRef, useMemo, useState } from 'react';
import {
  Image as ImageIcon, ZoomIn, ZoomOut, RotateCcw, FileCode,
  Pencil, Plus, Trash2, Check, X,
} from 'lucide-react';
import { MindmapNode } from '@/lib/types';

interface MindmapVisualProps {
  nodes: MindmapNode[];
  filename?: string;
  canExport?: boolean;
  onExportBlocked?: () => void;
  onNodesChange?: (updatedNodes: MindmapNode[]) => void;
}

interface LayoutNode {
  id: string;
  label: string;
  description: string;
  labelLines: string[];
  descriptionLines: string[];
  parentId: string | null;
  x: number;
  y: number;
  width: number;
  height: number;
  depth: number;
  colorIndex: number;
}

interface LayoutEdge {
  id: string;
  source: LayoutNode;
  target: LayoutNode;
  color: string;
}

const BRANCH_COLORS = [
  '#5a6cf0', // Brand Blue
  '#a855f7', // Purple
  '#06b6d4', // Cyan
  '#10b981', // Emerald
  '#f59e0b', // Amber
  '#ec4899', // Pink
  '#6366f1', // Indigo
];

const LABEL_LINE_HEIGHT = 18;
const DESC_LINE_HEIGHT = 16;
const NODE_PAD_TOP = 13;
const NODE_PAD_BOTTOM = 13;
const NODE_PAD_X = 32; // 16px left + 16px right

function estimateTextWidth(text: string, fontSize: number): number {
  let total = 0;
  for (const ch of text) {
    if ('MWĐÔƠƯ@%—“”'.includes(ch)) {
      total += fontSize * 0.78;
    } else if ('iljtfrI1.,:;\'"()[]!| '.includes(ch)) {
      total += fontSize * 0.34;
    } else if ((ch >= 'A' && ch <= 'Z') || (ch.toUpperCase() === ch && ch.toLowerCase() !== ch)) {
      total += fontSize * 0.66;
    } else {
      total += fontSize * 0.55;
    }
  }
  return total;
}

function wrapTextByPixelWidth(text: string, maxPixelWidth: number, fontSize: number): string[] {
  const cleaned = (text || '').replace(/\s+/g, ' ').trim();
  if (!cleaned) return [];
  const words = cleaned.split(' ');
  const lines: string[] = [];
  let currentLine = '';

  for (const word of words) {
    const candidate = currentLine ? `${currentLine} ${word}` : word;
    if (currentLine && estimateTextWidth(candidate, fontSize) > maxPixelWidth) {
      lines.push(currentLine);
      currentLine = word;
    } else {
      currentLine = candidate;
    }
  }
  if (currentLine) {
    lines.push(currentLine);
  }
  return lines;
}

function stripSlideTag(text: string): string {
  return (text || '').replace(/\[?\bSlide\s*\d+\]?\s*[:\-–.]?\s*/gi, '').replace(/\s+/g, ' ').trim();
}

export function MindmapVisual({
  nodes,
  filename = 'docmind',
  canExport = true,
  onExportBlocked,
  onNodesChange,
}: MindmapVisualProps) {
  const svgRef = useRef<SVGSVGElement>(null);
  const [zoom, setZoom] = useState(1);
  const [exporting, setExporting] = useState(false);
  const [localNodes, setLocalNodes] = useState<MindmapNode[]>(nodes);
  const [editingNodeId, setEditingNodeId] = useState<string | null>(null);
  const [draftLabel, setDraftLabel] = useState('');
  const [draftDescription, setDraftDescription] = useState('');

  useEffect(() => {
    setLocalNodes(nodes);
  }, [nodes]);

  const selectNodeForEdit = (nodeId: string, sourceList: MindmapNode[] = localNodes) => {
    const target = sourceList.find((item) => item.id === nodeId);
    if (!target) return;
    setEditingNodeId(target.id);
    setDraftLabel(stripSlideTag(target.label));
    setDraftDescription(stripSlideTag(target.description || ''));
  };

  const handleSaveNodeEdit = () => {
    if (!editingNodeId) return;
    const cleanLabel = draftLabel.trim() || 'Ý chính';
    const cleanDesc = draftDescription.trim();
    const updated = localNodes.map((item) =>
      item.id === editingNodeId
        ? { ...item, label: cleanLabel, description: cleanDesc }
        : item
    );
    setLocalNodes(updated);
    onNodesChange?.(updated);
  };

  const handleAddChildNode = () => {
    if (!editingNodeId) return;
    const newId = `n_${Date.now().toString(36)}`;
    const newChild: MindmapNode = {
      id: newId,
      label: 'Nhánh mới',
      description: 'Nhập nội dung chi tiết cho nhánh này...',
      parent_id: editingNodeId,
    };
    const updated = [...localNodes, newChild];
    setLocalNodes(updated);
    onNodesChange?.(updated);
    selectNodeForEdit(newId, updated);
  };

  const handleDeleteNode = () => {
    if (!editingNodeId) return;
    const target = localNodes.find((item) => item.id === editingNodeId);
    if (!target || target.parent_id === null || localNodes.length <= 1) return;

    const toDelete = new Set<string>([editingNodeId]);
    let changed = true;
    while (changed) {
      changed = false;
      for (const item of localNodes) {
        if (item.parent_id && toDelete.has(item.parent_id) && !toDelete.has(item.id)) {
          toDelete.add(item.id);
          changed = true;
        }
      }
    }
    const updated = localNodes.filter((item) => !toDelete.has(item.id));
    setLocalNodes(updated);
    onNodesChange?.(updated);
    setEditingNodeId(null);
  };

  // ── Tính toán tọa độ cây Mindmap (hiển thị trọn vẹn nội dung) ──────────────
  const { layoutNodes, layoutEdges, viewBoxWidth, viewBoxHeight } = useMemo(() => {
    if (!localNodes || localNodes.length === 0) {
      return { layoutNodes: [], layoutEdges: [], viewBoxWidth: 800, viewBoxHeight: 400 };
    }

    // Xây dựng cây quan hệ cha-con
    const childrenMap = new Map<string | null, MindmapNode[]>();
    const nodeIds = new Set(localNodes.map((n) => n.id));

    localNodes.forEach((n) => {
      const rawPid = n.parent_id ?? null;
      const pid = rawPid && nodeIds.has(rawPid) && rawPid !== n.id ? rawPid : null;
      if (!childrenMap.has(pid)) childrenMap.set(pid, []);
      childrenMap.get(pid)!.push(n);
    });

    // Tìm các node gốc
    let roots = childrenMap.get(null) ?? [];
    if (roots.length === 0 && localNodes.length > 0) {
      roots = [localNodes[0]];
    }

    const HORIZONTAL_GAP = 64;
    const VERTICAL_GAP = 18;
    const PADDING_X = 36;
    const PADDING_Y = 36;

    let currentY = PADDING_Y;
    const calculatedNodes: LayoutNode[] = [];
    const calculatedEdges: LayoutEdge[] = [];
    const idToLayoutNode = new Map<string, LayoutNode>();

    function shiftSubtreeY(nodeId: string, deltaY: number) {
      const target = idToLayoutNode.get(nodeId);
      if (target) {
        target.y += deltaY;
      }
      const kids = childrenMap.get(nodeId) ?? [];
      kids.forEach((k) => shiftSubtreeY(k.id, deltaY));
    }

    // Đệ quy tính vị trí Y và kích thước hộp chứa trọn vẹn văn bản cho từng node
    function layoutSubtree(
      node: MindmapNode,
      depth: number,
      colorIdx: number
    ): { y: number; height: number } {
      const children = childrenMap.get(node.id) ?? [];
      const isRoot = depth === 0;
      const label = stripSlideTag(node.label) || 'Ý chính';
      let description = stripSlideTag(node.description || '');
      if (description.toLowerCase() === label.toLowerCase()) {
        description = '';
      }

      const labelFontSize = isRoot ? 13.5 : 12.5;
      const descFontSize = 11.5;

      let width: number;
      if (!description) {
        const singleW = Math.ceil(estimateTextWidth(label, labelFontSize) + NODE_PAD_X + 10);
        width = Math.max(180, Math.min(320, singleW));
      } else if (isRoot) {
        width = 320;
      } else if (depth === 1) {
        width = description.length > 130 ? 340 : 310;
      } else {
        width = description.length > 150 ? 375 : 340;
      }

      const maxTextWidth = width - NODE_PAD_X;
      const labelLines = wrapTextByPixelWidth(label, maxTextWidth, labelFontSize);
      const descriptionLines = description
        ? wrapTextByPixelWidth(description, maxTextWidth, descFontSize)
        : [];

      const dividerGap = descriptionLines.length > 0 ? 12 : 0;
      const contentHeight =
        labelLines.length * LABEL_LINE_HEIGHT +
        dividerGap +
        descriptionLines.length * DESC_LINE_HEIGHT;
      const height = Math.max(44, Math.ceil(NODE_PAD_TOP + contentHeight + NODE_PAD_BOTTOM));

      const subtreeStartY = currentY;

      if (children.length === 0) {
        const y = currentY;
        currentY += height + VERTICAL_GAP;

        const layoutNode: LayoutNode = {
          id: node.id,
          label,
          description,
          labelLines,
          descriptionLines,
          parentId: node.parent_id,
          x: 0,
          y,
          width,
          height,
          depth,
          colorIndex: colorIdx,
        };
        calculatedNodes.push(layoutNode);
        idToLayoutNode.set(node.id, layoutNode);
        return { y: y + height / 2, height };
      }

      // Có con: vị trí Y của cha là trung bình tâm Y của con đầu và con cuối
      const childYPositions: number[] = [];
      children.forEach((child, idx) => {
        const branchColor = depth === 0 ? idx % BRANCH_COLORS.length : colorIdx;
        const res = layoutSubtree(child, depth + 1, branchColor);
        childYPositions.push(res.y);
      });

      let avgY = (childYPositions[0] + childYPositions[childYPositions.length - 1]) / 2;
      let nodeY = avgY - height / 2;

      // Nếu hộp cha cao hơn tổng chiều cao các nhánh con, đẩy nhánh con xuống để không đè lên nhánh trên
      if (nodeY < subtreeStartY) {
        const shift = subtreeStartY - nodeY;
        children.forEach((child) => shiftSubtreeY(child.id, shift));
        nodeY = subtreeStartY;
        avgY += shift;
      }

      currentY = Math.max(currentY, nodeY + height + VERTICAL_GAP);

      const layoutNode: LayoutNode = {
        id: node.id,
        label,
        description,
        labelLines,
        descriptionLines,
        parentId: node.parent_id,
        x: 0,
        y: nodeY,
        width,
        height,
        depth,
        colorIndex: colorIdx,
      };
      calculatedNodes.push(layoutNode);
      idToLayoutNode.set(node.id, layoutNode);
      return { y: avgY, height };
    }

    // Duyệt qua các root
    roots.forEach((root, idx) => {
      layoutSubtree(root, 0, idx % BRANCH_COLORS.length);
      currentY += 28;
    });

    // Đảm bảo không có node nào bị tràn lên trên PADDING_Y
    const minY = Math.min(...calculatedNodes.map((n) => n.y));
    if (minY < PADDING_Y) {
      const fixShift = PADDING_Y - minY;
      calculatedNodes.forEach((n) => {
        n.y += fixShift;
      });
    }

    // Tính tọa độ X dựa theo depth
    const depthMaxWidth = new Map<number, number>();
    calculatedNodes.forEach((n) => {
      const maxW = depthMaxWidth.get(n.depth) ?? 0;
      if (n.width > maxW) depthMaxWidth.set(n.depth, n.width);
    });

    const depthXOffset = new Map<number, number>();
    let runningX = PADDING_X;
    const maxDepth = Math.max(...calculatedNodes.map((n) => n.depth), 0);

    for (let d = 0; d <= maxDepth; d++) {
      depthXOffset.set(d, runningX);
      const w = depthMaxWidth.get(d) ?? 200;
      runningX += w + HORIZONTAL_GAP;
    }

    calculatedNodes.forEach((n) => {
      n.x = depthXOffset.get(n.depth) ?? PADDING_X;
    });

    // Tạo edges nối cha -> con
    calculatedNodes.forEach((n) => {
      if (n.parentId && idToLayoutNode.has(n.parentId)) {
        const parent = idToLayoutNode.get(n.parentId)!;
        calculatedEdges.push({
          id: `e-${parent.id}-${n.id}`,
          source: parent,
          target: n,
          color: BRANCH_COLORS[n.colorIndex % BRANCH_COLORS.length],
        });
      }
    });

    // Tính viewBox tổng thể bao trọn 100% các node từ trên xuống dưới, trái sang phải
    let maxX = 800;
    let maxY = 360;
    calculatedNodes.forEach((n) => {
      if (n.x + n.width + PADDING_X > maxX) maxX = n.x + n.width + PADDING_X;
      if (n.y + n.height + PADDING_Y > maxY) maxY = n.y + n.height + PADDING_Y;
    });

    return {
      layoutNodes: calculatedNodes,
      layoutEdges: calculatedEdges,
      viewBoxWidth: Math.ceil(maxX),
      viewBoxHeight: Math.ceil(maxY),
    };
  }, [localNodes]);

  const serializeFullSizeSvg = () => {
    if (!svgRef.current) return '';
    const clone = svgRef.current.cloneNode(true) as SVGSVGElement;
    clone.setAttribute('width', String(viewBoxWidth));
    clone.setAttribute('height', String(viewBoxHeight));
    clone.style.width = `${viewBoxWidth}px`;
    clone.style.height = `${viewBoxHeight}px`;
    return new XMLSerializer().serializeToString(clone);
  };

  // ── Xuất ảnh PNG chất lượng cao (2x DPI) ──────────────────────────────────
  const exportAsPng = async () => {
    if (!svgRef.current) return;
    setExporting(true);

    try {
      const svgString = serializeFullSizeSvg();
      const svgBlob = new Blob([svgString], { type: 'image/svg+xml;charset=utf-8' });
      const url = URL.createObjectURL(svgBlob);

      const img = new Image();
      img.onload = () => {
        const scale = 2; // Độ nét gấp đôi (HD)
        const canvas = document.createElement('canvas');
        canvas.width = viewBoxWidth * scale;
        canvas.height = viewBoxHeight * scale;
        const ctx = canvas.getContext('2d');
        if (!ctx) return;

        // Vẽ nền tối đồng bộ UI
        ctx.fillStyle = '#0f0f1a';
        ctx.fillRect(0, 0, canvas.width, canvas.height);

        // Vẽ lưới chấm mờ nhẹ phía sau
        ctx.fillStyle = 'rgba(255, 255, 255, 0.05)';
        for (let x = 0; x < canvas.width; x += 40 * scale) {
          for (let y = 0; y < canvas.height; y += 40 * scale) {
            ctx.beginPath();
            ctx.arc(x, y, 1.5 * scale, 0, Math.PI * 2);
            ctx.fill();
          }
        }

        ctx.scale(scale, scale);
        ctx.drawImage(img, 0, 0);

        // Tạo liên kết tải về
        const pngUrl = canvas.toDataURL('image/png');
        const link = document.createElement('a');
        const cleanName = filename.replace(/\.[^/.]+$/, '');
        link.download = `${cleanName}_mindmap.png`;
        link.href = pngUrl;
        document.body.appendChild(link);
        link.click();
        document.body.removeChild(link);
        URL.revokeObjectURL(url);
        setExporting(false);
      };

      img.src = url;
    } catch (e) {
      console.error('Lỗi xuất PNG:', e);
      setExporting(false);
    }
  };

  // ── Xuất file vector SVG ───────────────────────────────────────────────────
  const exportAsSvg = () => {
    if (!svgRef.current) return;
    const svgString = serializeFullSizeSvg();
    const blob = new Blob([svgString], { type: 'image/svg+xml;charset=utf-8' });
    const url = URL.createObjectURL(blob);
    const link = document.createElement('a');
    const cleanName = filename.replace(/\.[^/.]+$/, '');
    link.download = `${cleanName}_mindmap.svg`;
    link.href = url;
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);
    URL.revokeObjectURL(url);
  };

  return (
    <div className="flex flex-col space-y-3">
      {/* Thanh công cụ xuất ảnh & phóng to */}
      <div className="flex items-center justify-between px-2 py-1 bg-surface-800/40 rounded-xl border border-[rgba(90,108,240,0.12)]">
        <div className="flex items-center gap-2">
          <button
            onClick={() => canExport ? exportAsPng() : onExportBlocked?.()}
            disabled={exporting}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-brand-500/20 text-brand-300 hover:bg-brand-500/30 border border-brand-500/30 transition-all cursor-pointer disabled:opacity-50"
            title={canExport ? 'Xuất thành ảnh PNG chất lượng cao' : 'Đăng nhập để tải mindmap'}
          >
            <ImageIcon size={14} />
            {exporting ? 'Đang xuất...' : 'Xuất ảnh PNG'}
          </button>

          <button
            onClick={() => canExport ? exportAsSvg() : onExportBlocked?.()}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-surface-700 hover:bg-surface-600 text-slate-300 border border-[rgba(255,255,255,0.08)] transition-all cursor-pointer"
            title={canExport ? 'Xuất file vector SVG không vỡ nét' : 'Đăng nhập để tải mindmap'}
          >
            <FileCode size={14} />
            Xuất SVG
          </button>

          <button
            type="button"
            onClick={() => {
              if (editingNodeId) {
                setEditingNodeId(null);
              } else if (localNodes.length > 0) {
                selectNodeForEdit(localNodes[0].id);
              }
            }}
            className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium border transition-all cursor-pointer ${
              editingNodeId
                ? 'bg-amber-500/20 text-amber-200 border-amber-400/40'
                : 'bg-surface-700 hover:bg-surface-600 text-slate-300 border-[rgba(255,255,255,0.08)]'
            }`}
            title="Chỉnh sửa nội dung, thêm hoặc xóa nhánh trên Mindmap"
          >
            <Pencil size={13} />
            {editingNodeId ? 'Đóng chỉnh sửa' : 'Chỉnh sửa Mindmap'}
          </button>
        </div>

        <div className="flex items-center gap-1">
          <button
            onClick={() => setZoom((z) => Math.max(0.5, Number((z - 0.15).toFixed(2))))}
            className="p-1.5 text-slate-400 hover:text-slate-200 hover:bg-white/5 rounded-lg transition-all"
            title="Thu nhỏ"
          >
            <ZoomOut size={15} />
          </button>
          <span className="text-[11px] font-mono text-slate-400 min-w-[42px] text-center">
            {Math.round(zoom * 100)}%
          </span>
          <button
            onClick={() => setZoom((z) => Math.min(2.0, Number((z + 0.15).toFixed(2))))}
            className="p-1.5 text-slate-400 hover:text-slate-200 hover:bg-white/5 rounded-lg transition-all"
            title="Phóng to"
          >
            <ZoomIn size={15} />
          </button>
          <button
            onClick={() => setZoom(1)}
            className="p-1.5 text-slate-400 hover:text-slate-200 hover:bg-white/5 rounded-lg transition-all ml-1"
            title="Vừa toàn bộ khung hình (100%)"
          >
            <RotateCcw size={13} />
          </button>
        </div>
      </div>

      {/* Bảng chỉnh sửa trực tiếp nhánh Mindmap */}
      {editingNodeId ? (
        <div className="rounded-xl border border-brand-500/30 bg-surface-800/80 p-3.5 shadow-lg space-y-3">
          <div className="flex flex-wrap items-center justify-between gap-2">
            <div className="flex items-center gap-2">
              <span className="inline-flex items-center gap-1.5 text-xs font-semibold text-brand-300">
                <Pencil size={13} /> Đang chỉnh sửa nhánh:
              </span>
              <select
                value={editingNodeId}
                onChange={(e) => selectNodeForEdit(e.target.value)}
                className="rounded-lg border border-white/10 bg-surface-900 px-2.5 py-1 text-xs text-slate-200 max-w-[320px]"
              >
                {localNodes.map((item, idx) => (
                  <option key={item.id} value={item.id}>
                    {idx + 1}. {stripSlideTag(item.label)}
                  </option>
                ))}
              </select>
            </div>
            <span className="text-[11px] text-slate-400">
              Bạn cũng có thể nhấn trực tiếp vào ô bất kỳ trên sơ đồ bên dưới để chọn
            </span>
          </div>

          <div className="grid gap-3 sm:grid-cols-2">
            <div>
              <label className="block text-[11px] font-medium text-slate-400 mb-1">
                Tiêu đề nhánh
              </label>
              <input
                type="text"
                value={draftLabel}
                onChange={(e) => setDraftLabel(e.target.value)}
                className="w-full rounded-lg border border-white/10 bg-surface-900/90 px-3 py-2 text-xs text-slate-100 focus:border-brand-400 focus:outline-none"
                placeholder="Nhập tiêu đề nhánh..."
              />
            </div>
            <div>
              <label className="block text-[11px] font-medium text-slate-400 mb-1">
                Nội dung chi tiết
              </label>
              <textarea
                rows={2}
                value={draftDescription}
                onChange={(e) => setDraftDescription(e.target.value)}
                className="w-full rounded-lg border border-white/10 bg-surface-900/90 px-3 py-1.5 text-xs text-slate-100 focus:border-brand-400 focus:outline-none"
                placeholder="Nhập giải thích chi tiết (để trống nếu chỉ hiện tiêu đề)..."
              />
            </div>
          </div>

          <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={handleSaveNodeEdit}
                className="inline-flex items-center gap-1.5 rounded-lg bg-brand-600 hover:bg-brand-500 px-3 py-1.5 text-xs font-semibold text-white transition-colors cursor-pointer"
              >
                <Check size={13} /> Lưu thay đổi
              </button>
              <button
                type="button"
                onClick={handleAddChildNode}
                className="inline-flex items-center gap-1.5 rounded-lg border border-emerald-500/30 bg-emerald-500/15 hover:bg-emerald-500/25 px-3 py-1.5 text-xs font-medium text-emerald-300 transition-colors cursor-pointer"
              >
                <Plus size={13} /> Thêm nhánh con
              </button>
              {localNodes.find((item) => item.id === editingNodeId)?.parent_id !== null && (
                <button
                  type="button"
                  onClick={handleDeleteNode}
                  className="inline-flex items-center gap-1.5 rounded-lg border border-rose-500/30 bg-rose-500/15 hover:bg-rose-500/25 px-3 py-1.5 text-xs font-medium text-rose-300 transition-colors cursor-pointer"
                >
                  <Trash2 size={13} /> Xóa nhánh này
                </button>
              )}
            </div>
            <button
              type="button"
              onClick={() => setEditingNodeId(null)}
              className="inline-flex items-center gap-1 rounded-lg border border-white/10 px-2.5 py-1.5 text-xs text-slate-400 hover:bg-white/5 hover:text-slate-200 cursor-pointer"
            >
              <X size={13} /> Đóng
            </button>
          </div>
        </div>
      ) : (
        <p className="text-[11px] text-slate-500 px-1">
          💡 Mẹo: Nhấn nút <span className="text-slate-300 font-medium">Chỉnh sửa Mindmap</span> hoặc nhấn trực tiếp vào bất kỳ ô nào trên sơ đồ để sửa nội dung, thêm nhánh con hoặc xóa nhánh.
        </p>
      )}

      {/* Khu vực vẽ sơ đồ SVG hiển thị trọn vẹn từ trên xuống dưới */}
      <div className="w-full overflow-x-auto rounded-xl border border-[rgba(90,108,240,0.12)] bg-[#0f0f1a] p-3 sm:p-4">
        <svg
          ref={svgRef}
          width={viewBoxWidth}
          height={viewBoxHeight}
          viewBox={`0 0 ${viewBoxWidth} ${viewBoxHeight}`}
          xmlns="http://www.w3.org/2000/svg"
          className="block mx-auto"
          style={{
            width: `${Math.round(zoom * 100)}%`,
            minWidth: zoom > 1 ? `${Math.round(viewBoxWidth * zoom)}px` : undefined,
            height: 'auto',
            backgroundColor: '#0f0f1a',
          }}
        >
          <defs>
            {/* Lưới chấm nền */}
            <pattern id="dot-grid" width="24" height="24" patternUnits="userSpaceOnUse">
              <circle cx="2" cy="2" r="1" fill="rgba(255,255,255,0.06)" />
            </pattern>

            {/* Gradient cho node gốc */}
            <linearGradient id="root-grad" x1="0%" y1="0%" x2="100%" y2="100%">
              <stop offset="0%" stopColor="#4f46e5" />
              <stop offset="100%" stopColor="#7c3aed" />
            </linearGradient>

            {/* Filter đổ bóng */}
            <filter id="node-shadow" x="-10%" y="-10%" width="130%" height="130%">
              <feDropShadow dx="0" dy="4" stdDeviation="6" floodColor="#000000" floodOpacity="0.4" />
            </filter>
          </defs>

          {/* Nền lưới */}
          <rect width={viewBoxWidth} height={viewBoxHeight} fill="#0f0f1a" />
          <rect width={viewBoxWidth} height={viewBoxHeight} fill="url(#dot-grid)" />

          {/* Các đường nhánh cong (Bézier curves) */}
          <g className="edges">
            {layoutEdges.map((e) => {
              const x1 = e.source.x + e.source.width;
              const y1 = e.source.y + e.source.height / 2;
              const x2 = e.target.x;
              const y2 = e.target.y + e.target.height / 2;
              const cx1 = x1 + (x2 - x1) * 0.5;
              const cy1 = y1;
              const cx2 = x1 + (x2 - x1) * 0.5;
              const cy2 = y2;
              const path = `M ${x1} ${y1} C ${cx1} ${cy1}, ${cx2} ${cy2}, ${x2} ${y2}`;

              return (
                <path
                  key={e.id}
                  d={path}
                  fill="none"
                  stroke={e.color}
                  strokeWidth="2.2"
                  strokeOpacity="0.75"
                  strokeLinecap="round"
                />
              );
            })}
          </g>

          {/* Các Node hiển thị đầy đủ tiêu đề + toàn bộ nội dung mô tả */}
          <g className="nodes">
            {layoutNodes.map((n) => {
              const isRoot = n.depth === 0;
              const color = BRANCH_COLORS[n.colorIndex % BRANCH_COLORS.length];
              const hasDesc = n.descriptionLines.length > 0;
              const textX = isRoot && !hasDesc ? n.width / 2 : 16;
              const textAnchor = isRoot && !hasDesc ? 'middle' : 'start';
              const labelStartY = hasDesc
                ? NODE_PAD_TOP + 13
                : (n.height - n.labelLines.length * LABEL_LINE_HEIGHT) / 2 + 13;
              const dividerY = NODE_PAD_TOP + n.labelLines.length * LABEL_LINE_HEIGHT + 5;
              const descStartY = dividerY + 7 + 11;

              const isSelected = editingNodeId === n.id;

              return (
                <g
                  key={n.id}
                  transform={`translate(${n.x}, ${n.y})`}
                  filter="url(#node-shadow)"
                  onClick={() => selectNodeForEdit(n.id)}
                  className="cursor-pointer"
                >
                  {/* Hộp node */}
                  <rect
                    width={n.width}
                    height={n.height}
                    rx={isRoot ? 14 : 10}
                    fill={isRoot ? 'url(#root-grad)' : '#1e1e35'}
                    stroke={isSelected ? '#fbbf24' : isRoot ? 'rgba(255,255,255,0.4)' : color}
                    strokeWidth={isSelected ? 2.5 : isRoot ? 1.5 : 1.2}
                    strokeOpacity={isSelected ? 1 : isRoot ? 0.85 : 0.65}
                  />

                  {/* Vạch màu bên trái cho node con */}
                  {!isRoot && (
                    <rect
                      x={0}
                      y={4}
                      width={4}
                      height={n.height - 8}
                      rx={2}
                      fill={color}
                    />
                  )}

                  {/* Tiêu đề node (tự động xuống dòng đầy đủ) */}
                  <text
                    x={textX}
                    y={labelStartY}
                    textAnchor={textAnchor}
                    fill={isRoot ? '#ffffff' : '#f8fafc'}
                    fontSize={isRoot ? '13.5' : '12.5'}
                    fontWeight={isRoot ? '700' : '600'}
                    fontFamily="Inter, -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif"
                  >
                    {n.labelLines.map((line, idx) => (
                      <tspan
                        key={idx}
                        x={textX}
                        dy={idx === 0 ? 0 : LABEL_LINE_HEIGHT}
                      >
                        {line}
                      </tspan>
                    ))}
                  </text>

                  {/* Đường kẻ phân cách nhẹ và toàn bộ nội dung giải thích */}
                  {hasDesc && (
                    <>
                      <line
                        x1={16}
                        y1={dividerY}
                        x2={n.width - 16}
                        y2={dividerY}
                        stroke={isRoot ? 'rgba(255,255,255,0.3)' : color}
                        strokeOpacity={isRoot ? 0.45 : 0.28}
                        strokeWidth="1"
                      />
                      <text
                        x={16}
                        y={descStartY}
                        textAnchor="start"
                        fill={isRoot ? '#e2e8f0' : '#cbd5e1'}
                        fontSize="11.5"
                        fontWeight="400"
                        fontFamily="Inter, -apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif"
                      >
                        {n.descriptionLines.map((line, idx) => (
                          <tspan
                            key={idx}
                            x={16}
                            dy={idx === 0 ? 0 : DESC_LINE_HEIGHT}
                          >
                            {line}
                          </tspan>
                        ))}
                      </text>
                    </>
                  )}
                </g>
              );
            })}
          </g>
        </svg>
      </div>
    </div>
  );
}
