import { useEffect, useRef, type PointerEvent } from 'react';
import { kindLabels, type Layer, type NodeSummary } from './api';
import { cellForSlot, initialView, zoomAt, type View } from './navigation';

const icons = { theme: '◇', document: '▤', section: '§', semantic: '◫', block: '≡' };
type Props = { layer: Layer; view: View; selected?: string; onView: (view: View) => void; onOpen: (node: NodeSummary) => void; onUp: () => void };

export function MapViewport({ layer, view, selected, onView, onOpen, onUp }: Props) {
  const surface = useRef<HTMLDivElement>(null);
  const drag = useRef<{ id: number; x: number; y: number; view: View; moved: boolean } | null>(null);
  const suppressClick = useRef(false);
  const hasParent = layer.path.length > 0;
  const current = useRef({ layer, view, onView, onOpen, onUp, hasParent });
  current.current = { layer, view, onView, onOpen, onUp, hasParent };
  const wheelLock = useRef(0);

  useEffect(() => {
    const element = surface.current;
    if (!element) return;
    const wheel = (event: WheelEvent) => {
      event.preventDefault();
      if (Date.now() < wheelLock.current) return;
      const state = current.current;
      const delta = event.deltaY * (event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? 160 : 1);
      const scale = state.view.scale * Math.exp(-delta * 0.003);
      const target = event.target instanceof Element ? event.target.closest<HTMLElement>('[data-map-cell]') : null;
      const node = target && state.layer.children.find(child => child.id === target.dataset.mapCell);
      if (delta < 0 && scale >= 1.65 && node) {
        wheelLock.current = Date.now() + 360;
        state.onOpen(node);
        return;
      }
      if (delta > 0 && scale <= 0.67 && state.hasParent) {
        wheelLock.current = Date.now() + 360;
        state.onUp();
        return;
      }
      const rect = element.getBoundingClientRect();
      const next = zoomAt(state.view, { x: event.clientX - rect.left, y: event.clientY - rect.top }, scale);
      current.current = { ...state, view: next };
      state.onView(next);
    };
    element.addEventListener('wheel', wheel, { passive: false });
    return () => element.removeEventListener('wheel', wheel);
  }, []);

  function move(event: PointerEvent<HTMLDivElement>) {
    const gesture = drag.current;
    if (!gesture || event.pointerId !== gesture.id) return;
    const x = event.clientX - gesture.x, y = event.clientY - gesture.y;
    if (!gesture.moved && Math.hypot(x, y) < 6) return;
    if (!gesture.moved) event.currentTarget.setPointerCapture(event.pointerId);
    gesture.moved = true;
    suppressClick.current = true;
    onView({ x: gesture.view.x + x, y: gesture.view.y + y, scale: gesture.view.scale });
  }

  const zoom = (factor: number) => {
    const element = surface.current;
    if (element) onView(zoomAt(view, { x: element.clientWidth / 2, y: element.clientHeight / 2 }, view.scale * factor));
  };
  return <section className="km-map" aria-label="地图浏览">
    <div className="km-row km-map-tools">
      <span className="km-muted">点击下钻 · 滚轮缩放 · 拖动平移</span>
      <div className="km-row">
        <button type="button" onClick={() => zoom(0.8)} aria-label="缩小">−</button>
        <button type="button" onClick={() => zoom(1.25)} aria-label="放大">＋</button>
        <button type="button" onClick={() => onView(initialView)}>重置视图</button>
        <button type="button" disabled={!hasParent} onClick={onUp}>上一级</button>
      </div>
    </div>
    <div ref={surface} className="km-canvas" role="group" aria-label="地图区域" tabIndex={0}
      onKeyDown={event => {
        if (event.key === 'Escape' && hasParent) { event.preventDefault(); event.stopPropagation(); onUp(); }
        const pan = { ArrowDown: [0, -70], ArrowUp: [0, 70], ArrowLeft: [70, 0], ArrowRight: [-70, 0] }[event.key];
        if (pan && !event.altKey && !event.ctrlKey) { event.preventDefault(); onView({ ...view, x: view.x + pan[0], y: view.y + pan[1] }); }
      }}
      onPointerDown={event => {
        if (event.button !== 0 || !event.isPrimary) return;
        suppressClick.current = false;
        drag.current = { id: event.pointerId, x: event.clientX, y: event.clientY, view, moved: false };
      }}
      onPointerMove={move} onPointerUp={() => { drag.current = null; }} onPointerCancel={() => { drag.current = null; }}
      onPointerLeave={() => { if (!drag.current?.moved) drag.current = null; }}
      onClickCapture={event => { if (event.detail > 0 && suppressClick.current) { event.stopPropagation(); suppressClick.current = false; } }}>
      {layer.children.length === 0 && <p className="km-map-empty">此层没有已发布区域。可以导入文档或添加主题。</p>}
      <div className="km-plane" style={{ transform: `translate(${view.x}px, ${view.y}px) scale(${view.scale})` }}>
        {layer.children.map(node => {
          const { x, y } = cellForSlot(node.slot);
          return <button className="km-cell" type="button" key={node.id} data-map-cell={node.id} aria-current={selected === node.id ? 'true' : undefined}
            title={`${kindLabels[node.kind]} · ${node.label}`} style={{ left: x, top: y }} onClick={() => onOpen(node)}
            onFocus={event => {
              const element = surface.current;
              if (!element || !event.currentTarget.matches(':focus-visible')) return;
              const left = view.x + x * view.scale, top = view.y + y * view.scale;
              if (left < 0 || left + 216 * view.scale > element.clientWidth || top < 0 || top + 130 * view.scale > element.clientHeight) {
                onView({ ...view, x: 16 - x * view.scale, y: 16 - y * view.scale });
              }
            }}>
            <span className="km-cell-kind"><span aria-hidden="true">{icons[node.kind]}</span> {kindLabels[node.kind]}</span>
            <strong>{node.label}</strong><span className="km-cell-hint">{node.kind === 'block' ? '阅读原文' : '打开区域'} <span aria-hidden="true">→</span></span>
          </button>;
        })}
      </div>
    </div>
    <details className="km-region-list"><summary>区域列表（{layer.children.length}）</summary>
      <ul>{layer.children.map(node => <li key={node.id}><button type="button" onClick={() => onOpen(node)} aria-current={selected === node.id ? 'true' : undefined}>
        {kindLabels[node.kind]} · {node.label}</button></li>)}</ul>
    </details>
  </section>;
}
