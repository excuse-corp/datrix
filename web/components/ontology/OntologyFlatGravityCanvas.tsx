import type { OntologyEdge, OntologyNode } from '@/utils/ontology';
import {
  AimOutlined,
  BorderOutlined,
  ControlOutlined,
  MinusOutlined,
  PauseCircleOutlined,
  PlayCircleOutlined,
  PlusOutlined,
  PushpinOutlined,
} from '@ant-design/icons';
import { Button, Popover, Slider, Switch, Tooltip } from 'antd';
import { forwardRef, useCallback, useEffect, useImperativeHandle, useMemo, useRef, useState } from 'react';
import styles from './OntologyGraphCanvas.module.css';
import {
  buildFocusSets,
  buildLayerFocusSets,
  computeInitialClusterPositions,
  computeRadialEgoLayout,
  hexToRgba,
  mixHex,
  nodeSearchHaystack,
  resolveClusterColor,
  resolveEdgeColor,
  resolveNodeVisual,
  type OntologyEngineHandle,
  type OntologyGraphLayerFilter,
  type OntologyLens,
  type OntologyThemePalette,
  type PreparedGraphData,
  type PreparedOntologyEdge,
  type PreparedOntologyNode,
  type RadialEgoRing,
  type SelectedElement,
} from './ontologyGraphModel';

type SimNode = {
  id: string;
  x: number;
  y: number;
  vx: number;
  vy: number;
  mass: number;
  homeX: number;
  homeY: number;
  fx: number | null;
  fy: number | null;
  meta: PreparedOntologyNode;
};

type SimEdge = {
  meta: PreparedOntologyEdge;
  source: SimNode;
  target: SimNode;
};

type Point2D = { x: number; y: number };

type Camera2D = {
  x: number;
  y: number;
  zoom: number;
  targetX: number;
  targetY: number;
  targetZoom: number;
  animating: boolean;
};

type Props = {
  data: PreparedGraphData;
  palette: OntologyThemePalette;
  lens: OntologyLens;
  graphLayer: OntologyGraphLayerFilter;
  searchQuery: string;
  selected?: SelectedElement;
  hovered?: SelectedElement;
  neighborhoodOnly: boolean;
  neighborhoodCenter?: string;
  onSelect: (element?: SelectedElement) => void;
  onHover: (element?: SelectedElement) => void;
  onNodeDoubleClick: (node: OntologyNode) => void;
  onPositionsDirty: (positions: Record<string, { x: number; y: number }>) => void;
};

function computeConvexHull(points: Point2D[]): Point2D[] {
  if (points.length <= 3) return points;
  const sorted = [...points].sort((a, b) => (a.x === b.x ? a.y - b.y : a.x - b.x));
  const cross = (o: Point2D, a: Point2D, b: Point2D) => (a.x - o.x) * (b.y - o.y) - (a.y - o.y) * (b.x - o.x);

  const lower: Point2D[] = [];
  for (const p of sorted) {
    while (lower.length >= 2 && cross(lower[lower.length - 2], lower[lower.length - 1], p) <= 0) {
      lower.pop();
    }
    lower.push(p);
  }

  const upper: Point2D[] = [];
  for (let i = sorted.length - 1; i >= 0; i -= 1) {
    const p = sorted[i];
    while (upper.length >= 2 && cross(upper[upper.length - 2], upper[upper.length - 1], p) <= 0) {
      upper.pop();
    }
    upper.push(p);
  }

  lower.pop();
  upper.pop();
  return lower.concat(upper);
}

function drawSmoothClosedHull(ctx: CanvasRenderingContext2D, hull: Point2D[]) {
  if (hull.length < 3) return;
  ctx.beginPath();
  const len = hull.length;
  const firstMidX = (hull[len - 1].x + hull[0].x) / 2;
  const firstMidY = (hull[len - 1].y + hull[0].y) / 2;
  ctx.moveTo(firstMidX, firstMidY);
  for (let i = 0; i < len; i += 1) {
    const curr = hull[i];
    const next = hull[(i + 1) % len];
    const midX = (curr.x + next.x) / 2;
    const midY = (curr.y + next.y) / 2;
    ctx.quadraticCurveTo(curr.x, curr.y, midX, midY);
  }
  ctx.closePath();
}

function traceNodeShape(ctx: CanvasRenderingContext2D, type: OntologyNode['type'], x: number, y: number, r: number) {
  ctx.beginPath();
  if (type === 'entity') {
    ctx.arc(x, y, r, 0, Math.PI * 2);
    return;
  }
  if (type === 'metric') {
    const d = r * 1.14;
    ctx.moveTo(x, y - d);
    ctx.lineTo(x + d, y);
    ctx.lineTo(x, y + d);
    ctx.lineTo(x - d, y);
    ctx.closePath();
    return;
  }
  if (type === 'scene') {
    const s = r * 0.9;
    const corner = Math.max(3.5, r * 0.32);
    ctx.moveTo(x - s + corner, y - s);
    ctx.lineTo(x + s - corner, y - s);
    ctx.quadraticCurveTo(x + s, y - s, x + s, y - s + corner);
    ctx.lineTo(x + s, y + s - corner);
    ctx.quadraticCurveTo(x + s, y + s, x + s - corner, y + s);
    ctx.lineTo(x - s + corner, y + s);
    ctx.quadraticCurveTo(x - s, y + s, x - s, y + s - corner);
    ctx.lineTo(x - s, y - s + corner);
    ctx.quadraticCurveTo(x - s, y - s, x - s + corner, y - s);
    ctx.closePath();
    return;
  }
  if (type === 'rule') {
    const h = r * 1.15;
    ctx.moveTo(x, y - h);
    ctx.lineTo(x + h * 0.94, y + h * 0.76);
    ctx.lineTo(x - h * 0.94, y + h * 0.76);
    ctx.closePath();
    return;
  }
  if (type === 'analysis_path') {
    const d = r * 1.16;
    ctx.moveTo(x, y - d);
    ctx.lineTo(x + d * 0.76, y - d * 0.08);
    ctx.lineTo(x, y + d);
    ctx.lineTo(x - d * 0.76, y - d * 0.08);
    ctx.closePath();
    return;
  }
  // analysis_dimension & analysis_rule: clean minimal hexagon
  const hexR = r * 1.08;
  for (let i = 0; i < 6; i += 1) {
    const angle = (Math.PI / 3) * i - Math.PI / 6;
    const px = x + Math.cos(angle) * hexR;
    const py = y + Math.sin(angle) * hexR;
    if (i === 0) ctx.moveTo(px, py);
    else ctx.lineTo(px, py);
  }
  ctx.closePath();
}

function drawRoundedPill(ctx: CanvasRenderingContext2D, x: number, y: number, w: number, h: number, radius: number) {
  const r = Math.min(radius, w / 2, h / 2);
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.lineTo(x + w - r, y);
  ctx.quadraticCurveTo(x + w, y, x + w, y + r);
  ctx.lineTo(x + w, y + h - r);
  ctx.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
  ctx.lineTo(x + r, y + h);
  ctx.quadraticCurveTo(x, y + h, x, y + h - r);
  ctx.lineTo(x, y + r);
  ctx.quadraticCurveTo(x, y, x + r, y);
  ctx.closePath();
}

function edgeGeometry(edge: SimEdge) {
  const s = edge.source;
  const t = edge.target;
  if (s.id === t.id) {
    const r = s.meta.radius;
    const loop = 44 + Math.abs(edge.meta.curveOffset);
    return {
      isLoop: true as const,
      sx: s.x,
      sy: s.y,
      r,
      loop,
      labelX: s.x,
      labelY: s.y - loop * 1.1,
    };
  }
  const dx = t.x - s.x;
  const dy = t.y - s.y;
  const dist = Math.max(1, Math.hypot(dx, dy));
  const offset = edge.meta.curveOffset || (edge.meta.isCrossCluster ? 18 : 0);
  const cx = (s.x + t.x) / 2 - (dy / dist) * offset;
  const cy = (s.y + t.y) / 2 + (dx / dist) * offset;

  const startVecX = cx - s.x;
  const startVecY = cy - s.y;
  const startLen = Math.max(1, Math.hypot(startVecX, startVecY));
  const sx = s.x + (startVecX / startLen) * (s.meta.radius + 2);
  const sy = s.y + (startVecY / startLen) * (s.meta.radius + 2);

  const endVecX = cx - t.x;
  const endVecY = cy - t.y;
  const endLen = Math.max(1, Math.hypot(endVecX, endVecY));
  const tx = t.x + (endVecX / endLen) * (t.meta.radius + 4);
  const ty = t.y + (endVecY / endLen) * (t.meta.radius + 4);

  return {
    isLoop: false as const,
    sx,
    sy,
    cx,
    cy,
    tx,
    ty,
    labelX: (sx + 2 * cx + tx) / 4,
    labelY: (sy + 2 * cy + ty) / 4,
  };
}

function pointToQuadDistance(
  px: number,
  py: number,
  sx: number,
  sy: number,
  cx: number,
  cy: number,
  tx: number,
  ty: number,
) {
  let minSq = Infinity;
  const steps = 14;
  for (let i = 0; i <= steps; i += 1) {
    const u = i / steps;
    const inv = 1 - u;
    const bx = inv * inv * sx + 2 * inv * u * cx + u * u * tx;
    const by = inv * inv * sy + 2 * inv * u * cy + u * u * ty;
    const dSq = (px - bx) * (px - bx) + (py - by) * (py - by);
    if (dSq < minSq) minSq = dSq;
  }
  return Math.sqrt(minSq);
}

const OntologyFlatGravityCanvas = forwardRef<OntologyEngineHandle, Props>(function OntologyFlatGravityCanvas(
  {
    data,
    palette,
    lens,
    graphLayer,
    searchQuery,
    selected,
    hovered,
    neighborhoodOnly,
    neighborhoodCenter,
    onSelect,
    onHover,
    onNodeDoubleClick,
    onPositionsDirty,
  },
  ref,
) {
  const hostRef = useRef<HTMLDivElement>(null);
  const canvasRef = useRef<HTMLCanvasElement>(null);
  const minimapRef = useRef<HTMLCanvasElement>(null);

  const [physicsRunning, setPhysicsRunning] = useState(true);
  const [gravityStrength, setGravityStrength] = useState(1);
  const [clusterPull, setClusterPull] = useState(1.1);
  const [pinOnDrag, setPinOnDrag] = useState(true);
  const [minimapOpen, setMinimapOpen] = useState(true);
  const [zoomPercent, setZoomPercent] = useState(100);

  const simNodesRef = useRef<SimNode[]>([]);
  const simEdgesRef = useRef<SimEdge[]>([]);
  const alphaRef = useRef(0.92);
  const radialTargetsRef = useRef<Record<string, Point2D>>({});
  const radialRingsRef = useRef<RadialEgoRing[]>([]);
  const cameraRef = useRef<Camera2D>({
    x: 0,
    y: 0,
    zoom: 1,
    targetX: 0,
    targetY: 0,
    targetZoom: 1,
    animating: false,
  });

  const dragStateRef = useRef<{
    mode: 'none' | 'pan' | 'node';
    node?: SimNode;
    startClientX: number;
    startClientY: number;
    lastClientX: number;
    lastClientY: number;
    moved: boolean;
  }>({
    mode: 'none',
    startClientX: 0,
    startClientY: 0,
    lastClientX: 0,
    lastClientY: 0,
    moved: false,
  });

  const latestPropsRef = useRef({
    data,
    palette,
    lens,
    graphLayer,
    searchQuery,
    selected,
    hovered,
    neighborhoodOnly,
    neighborhoodCenter,
    physicsRunning,
    gravityStrength,
    clusterPull,
    pinOnDrag,
    minimapOpen,
  });
  latestPropsRef.current = {
    data,
    palette,
    lens,
    graphLayer,
    searchQuery,
    selected,
    hovered,
    neighborhoodOnly,
    neighborhoodCenter,
    physicsRunning,
    gravityStrength,
    clusterPull,
    pinOnDrag,
    minimapOpen,
  };

  const focusSets = useMemo(() => buildFocusSets(hovered ?? selected, data.edges), [data.edges, hovered, selected]);
  const layerFocusSets = useMemo(
    () => buildLayerFocusSets(graphLayer, data.nodes, data.edges),
    [data.edges, data.nodes, graphLayer],
  );
  const focusSetsRef = useRef({ focusSets, layerFocusSets });
  focusSetsRef.current = { focusSets, layerFocusSets };

  const fitView = useCallback((animate = true) => {
    const host = hostRef.current;
    const nodes = simNodesRef.current;
    if (!host || !nodes.length) return;
    const rect = host.getBoundingClientRect();
    if (!rect.width || !rect.height) return;

    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    const isRadial = latestPropsRef.current.neighborhoodOnly && Boolean(latestPropsRef.current.neighborhoodCenter);
    const targets = radialTargetsRef.current;
    nodes.forEach(n => {
      const px = isRadial && targets[n.id] ? targets[n.id].x : n.x;
      const py = isRadial && targets[n.id] ? targets[n.id].y : n.y;
      const pad = n.meta.radius + 52;
      minX = Math.min(minX, px - pad);
      maxX = Math.max(maxX, px + pad);
      minY = Math.min(minY, py - pad);
      maxY = Math.max(maxY, py + pad);
    });

    const contentW = Math.max(240, maxX - minX);
    const contentH = Math.max(200, maxY - minY);
    const zoom = Math.max(
      0.24,
      Math.min(1.28, Math.min((rect.width * 0.84) / contentW, (rect.height * 0.82) / contentH)),
    );
    const cx = (minX + maxX) / 2;
    const cy = (minY + maxY) / 2;
    const targetX = rect.width / 2 - cx * zoom;
    const targetY = rect.height / 2 - cy * zoom;

    const cam = cameraRef.current;
    cam.targetX = targetX;
    cam.targetY = targetY;
    cam.targetZoom = zoom;
    if (!animate) {
      cam.x = targetX;
      cam.y = targetY;
      cam.zoom = zoom;
      cam.animating = false;
    } else {
      cam.animating = true;
    }
    setZoomPercent(Math.round(zoom * 100));
  }, []);

  const focusNode = useCallback((nodeId: string) => {
    const host = hostRef.current;
    const node = simNodesRef.current.find(n => n.id === nodeId);
    if (!host || !node) return;
    const rect = host.getBoundingClientRect();
    const cam = cameraRef.current;
    const nextZoom = Math.max(cam.zoom, 1.15);
    cam.targetZoom = nextZoom;
    cam.targetX = rect.width / 2 - node.x * nextZoom;
    cam.targetY = rect.height / 2 - node.y * nextZoom;
    cam.animating = true;
    setZoomPercent(Math.round(nextZoom * 100));
  }, []);

  const focusEdge = useCallback((edgeId: string) => {
    const host = hostRef.current;
    const edge = simEdgesRef.current.find(e => e.meta.id === edgeId);
    if (!host || !edge) return;
    const rect = host.getBoundingClientRect();
    const cam = cameraRef.current;
    const mx = (edge.source.x + edge.target.x) / 2;
    const my = (edge.source.y + edge.target.y) / 2;
    const nextZoom = Math.max(cam.zoom, 1.02);
    cam.targetZoom = nextZoom;
    cam.targetX = rect.width / 2 - mx * nextZoom;
    cam.targetY = rect.height / 2 - my * nextZoom;
    cam.animating = true;
    setZoomPercent(Math.round(nextZoom * 100));
  }, []);

  const getPositions = useCallback(() => {
    const out: Record<string, { x: number; y: number }> = {};
    simNodesRef.current.forEach(n => {
      out[n.id] = { x: Math.round(n.x * 10) / 10, y: Math.round(n.y * 10) / 10 };
    });
    return out;
  }, []);

  const resetAutoLayout = useCallback(() => {
    const { data: currentData } = latestPropsRef.current;
    const seeded = computeInitialClusterPositions(currentData.nodes, currentData.clusters);
    simNodesRef.current.forEach(n => {
      const p = seeded[n.id];
      if (p) {
        n.x = p.x;
        n.y = p.y;
        n.homeX = p.x;
        n.homeY = p.y;
      }
      n.vx = 0;
      n.vy = 0;
      n.fx = null;
      n.fy = null;
    });
    alphaRef.current = 0.96;
    setPhysicsRunning(true);
    window.setTimeout(() => fitView(true), 260);
  }, [fitView]);

  const unpinAllNodes = useCallback(() => {
    simNodesRef.current.forEach(n => {
      n.fx = null;
      n.fy = null;
    });
    alphaRef.current = 0.68;
    setPhysicsRunning(true);
  }, []);

  useImperativeHandle(
    ref,
    () => ({
      fitView: () => fitView(true),
      focusNode,
      focusEdge,
      resetAutoLayout,
      getPositions,
    }),
    [fitView, focusEdge, focusNode, getPositions, resetAutoLayout],
  );

  // Sync simulation nodes/edges when prepared graph data or radial ego mode changes
  useEffect(() => {
    const existingMap = new Map(simNodesRef.current.map(n => [n.id, n]));
    const seeded = computeInitialClusterPositions(data.nodes, data.clusters);

    const nextNodes: SimNode[] = data.nodes.map(meta => {
      const seedPos = seeded[meta.id] ?? { x: 0, y: 0 };
      const mass = meta.isSatellite ? 0.58 : 1.15 + Math.sqrt(meta.degree) * 0.52;
      const prev = existingMap.get(meta.id);
      if (prev) {
        prev.meta = meta;
        prev.mass = mass;
        prev.homeX = seedPos.x;
        prev.homeY = seedPos.y;
        return prev;
      }
      const pos = meta.savedPos ?? seedPos;
      return {
        id: meta.id,
        x: pos.x,
        y: pos.y,
        vx: 0,
        vy: 0,
        mass,
        homeX: seedPos.x,
        homeY: seedPos.y,
        fx: meta.savedPos ? meta.savedPos.x : null,
        fy: meta.savedPos ? meta.savedPos.y : null,
        meta,
      };
    });

    const nodeById = new Map(nextNodes.map(n => [n.id, n]));
    const nextEdges: SimEdge[] = data.edges.flatMap(edge => {
      const source = nodeById.get(edge.source);
      const target = nodeById.get(edge.target);
      return source && target ? [{ meta: edge, source, target }] : [];
    });

    simNodesRef.current = nextNodes;
    simEdgesRef.current = nextEdges;

    if (neighborhoodOnly && neighborhoodCenter) {
      const radial = computeRadialEgoLayout(neighborhoodCenter, data.nodes, data.edges);
      radialTargetsRef.current = radial.positions;
      radialRingsRef.current = radial.rings;
      alphaRef.current = 0.6;
    } else {
      radialTargetsRef.current = {};
      radialRingsRef.current = [];
      alphaRef.current = data.hasSavedLayout ? 0.14 : 0.94;
    }

    const timer = window.setTimeout(() => fitView(true), 80);
    return () => window.clearTimeout(timer);
  }, [data, fitView, neighborhoodCenter, neighborhoodOnly]);

  useEffect(() => {
    alphaRef.current = Math.max(alphaRef.current, 0.52);
  }, [gravityStrength, clusterPull]);

  // Main 60fps simulation + low-saturation editorial Canvas render loop
  useEffect(() => {
    let rafId = 0;
    const startTime = performance.now();

    const stepPhysics = () => {
      const {
        physicsRunning: running,
        gravityStrength: gScale,
        clusterPull: cScale,
        neighborhoodOnly: isRadial,
        neighborhoodCenter: egoId,
      } = latestPropsRef.current;
      const nodes = simNodesRef.current;
      const edges = simEdgesRef.current;
      if (!nodes.length) return;

      // Radial Ego Focus mode
      if (isRadial && egoId) {
        const targets = radialTargetsRef.current;
        const draggingNode = dragStateRef.current.mode === 'node' ? dragStateRef.current.node : undefined;
        nodes.forEach(node => {
          if (draggingNode === node) return;
          if (node.fx !== null && node.fy !== null) {
            node.x = node.fx;
            node.y = node.fy;
            return;
          }
          const target = targets[node.id];
          if (!target) return;
          node.x += (target.x - node.x) * 0.14;
          node.y += (target.y - node.y) * 0.14;
          node.vx = 0;
          node.vy = 0;
        });
        return;
      }

      if (!running) return;
      const alpha = alphaRef.current;
      if (alpha < 0.002 && dragStateRef.current.mode !== 'node') return;

      const count = nodes.length;
      const baseCharge = 7600 * gScale;

      // 1. Pairwise repulsion (delicate satellite-satellite spacing vs generous core spacing)
      for (let i = 0; i < count; i += 1) {
        const a = nodes[i];
        if (a.meta.isIsolated) continue;
        for (let j = i + 1; j < count; j += 1) {
          const b = nodes[j];
          if (b.meta.isIsolated) continue;
          const dx = a.x - b.x || (i % 2 === 0 ? 0.25 : -0.25);
          const dy = a.y - b.y || (j % 2 === 0 ? 0.25 : -0.25);
          const distSq = dx * dx + dy * dy;
          const bothSat = a.meta.isSatellite && b.meta.isSatellite;
          const bothCore = !a.meta.isSatellite && !b.meta.isSatellite;
          const minDist = a.meta.radius + b.meta.radius + (bothSat ? 16 : bothCore ? 34 : 22);
          const clampedSq = Math.max(minDist * minDist * 0.5, distSq);
          if (clampedSq > 680 * 680) continue;
          const dist = Math.sqrt(clampedSq);
          const sameCluster = a.meta.clusterId === b.meta.clusterId;
          const pairScale = bothSat ? 0.28 : bothCore ? (sameCluster ? 1.05 : 1.38) : 0.52;
          const force = (baseCharge * pairScale) / clampedSq;
          const fx = (dx / dist) * force;
          const fy = (dy / dist) * force;
          a.vx += (fx / a.mass) * alpha;
          a.vy += (fy / a.mass) * alpha;
          b.vx -= (fx / b.mass) * alpha;
          b.vy -= (fy / b.mass) * alpha;

          if (dist < minDist) {
            const push = ((minDist - dist) * 0.26) / dist;
            const px = dx * push;
            const py = dy * push;
            a.vx += px;
            a.vy += py;
            b.vx -= px;
            b.vy -= py;
          }
        }
      }

      // 2. Role-aware Spring Forces (tight satellite petals around core entities!)
      edges.forEach(edge => {
        const s = edge.source;
        const t = edge.target;
        if (s === t) return;
        const dx = t.x - s.x;
        const dy = t.y - s.y;
        const dist = Math.max(1, Math.hypot(dx, dy));

        let restLength = 108;
        let stiffness = 0.028;
        if (edge.meta.isCrossCluster) {
          restLength = 245;
          stiffness = 0.008;
        } else if (edge.meta.isSatelliteTether) {
          // Short, snug orbital tether so dimensions/rules hug their owning entity!
          restLength = 62;
          stiffness = 0.046;
        }

        const force = (dist - restLength) * stiffness * alpha;
        const fx = (dx / dist) * force;
        const fy = (dy / dist) * force;
        s.vx += fx / s.mass;
        s.vy += fy / s.mass;
        t.vx -= fx / t.mass;
        t.vy -= fy / t.mass;
      });

      // 3. Real Scene Cluster Gravity + Clean Inter-Cluster Separation
      const centroids = new Map<string, { x: number; y: number; count: number }>();
      nodes.forEach(n => {
        if (n.meta.isIsolated) return;
        const entry = centroids.get(n.meta.clusterId) ?? { x: 0, y: 0, count: 0 };
        const weight = n.meta.isSatellite ? 0.35 : 1;
        entry.x += n.x * weight;
        entry.y += n.y * weight;
        entry.count += weight;
        centroids.set(n.meta.clusterId, entry);
      });
      const centroidList: Array<{ id: string; x: number; y: number; count: number }> = [];
      centroids.forEach((entry, id) => {
        entry.x /= Math.max(0.01, entry.count);
        entry.y /= Math.max(0.01, entry.count);
        centroidList.push({ id, ...entry });
      });

      const clusterPush = new Map<string, Point2D>();
      centroidList.forEach(c => clusterPush.set(c.id, { x: 0, y: 0 }));
      for (let i = 0; i < centroidList.length; i += 1) {
        const cA = centroidList[i];
        for (let j = i + 1; j < centroidList.length; j += 1) {
          const cB = centroidList[j];
          const dx = cA.x - cB.x || 1;
          const dy = cA.y - cB.y || 1;
          const dist = Math.max(80, Math.hypot(dx, dy));
          const idealGap = 310 + Math.sqrt(cA.count + cB.count) * 32;
          if (dist < idealGap) {
            const push = ((idealGap - dist) * 0.016 * cScale * alpha) / dist;
            clusterPush.get(cA.id)!.x += dx * push;
            clusterPush.get(cA.id)!.y += dy * push;
            clusterPush.get(cB.id)!.x -= dx * push;
            clusterPush.get(cB.id)!.y -= dy * push;
          }
        }
      }

      // Compute lowest Y of connected constellations so isolated shelf stays neatly anchored below
      let mainBottomY = 120;
      nodes.forEach(n => {
        if (!n.meta.isIsolated) mainBottomY = Math.max(mainBottomY, n.y + n.meta.radius);
      });
      const isolatedNodes = nodes.filter(n => n.meta.isIsolated);
      const isoTargetStartY = mainBottomY + 86;

      nodes.forEach(n => {
        if (n.fx !== null && n.fy !== null) {
          n.x = n.fx;
          n.y = n.fy;
          n.vx = 0;
          n.vy = 0;
          return;
        }

        // Isolated global rules glide gently onto their tidy horizontal ribbon
        if (n.meta.isIsolated) {
          const isoIdx = isolatedNodes.indexOf(n);
          const perRow = Math.min(10, Math.max(5, Math.ceil(Math.sqrt(isolatedNodes.length * 3.5))));
          const row = Math.floor(isoIdx / perRow);
          const col = isoIdx % perRow;
          const colsInRow = Math.min(perRow, isolatedNodes.length - row * perRow);
          const tx = (col - (colsInRow - 1) / 2) * 44;
          const ty = isoTargetStartY + row * 36;
          n.x += (tx - n.x) * 0.1;
          n.y += (ty - n.y) * 0.1;
          n.vx = 0;
          n.vy = 0;
          return;
        }

        const centroid = centroids.get(n.meta.clusterId);
        if (centroid && centroid.count >= 1.5) {
          const rolePull = n.meta.isSatellite ? 0.008 : 0.018 * (1 + Math.min(0.45, n.meta.degree * 0.03));
          const pull = rolePull * cScale * alpha;
          n.vx += (centroid.x - n.x) * pull;
          n.vy += (centroid.y - n.y) * pull;
        }
        const sep = clusterPush.get(n.meta.clusterId);
        if (sep && !n.meta.isSatellite) {
          n.vx += sep.x;
          n.vy += sep.y;
        }

        // Mild center gravity
        n.vx -= n.x * 0.002 * gScale * alpha;
        n.vy -= n.y * 0.002 * gScale * alpha;

        // Smooth viscous damping
        n.vx *= 0.83;
        n.vy *= 0.83;
        const speed = Math.hypot(n.vx, n.vy);
        if (speed > 24) {
          n.vx = (n.vx / speed) * 24;
          n.vy = (n.vy / speed) * 24;
        }
        n.x += n.vx;
        n.y += n.vy;
      });

      alphaRef.current = dragStateRef.current.mode === 'node' ? Math.max(alpha * 0.992, 0.28) : alpha * 0.985;
    };

    const drawFrame = (now: number) => {
      const tSec = (now - startTime) / 1000;
      const canvas = canvasRef.current;
      const host = hostRef.current;
      if (!canvas || !host) return;

      const rect = host.getBoundingClientRect();
      const dpr = Math.min(window.devicePixelRatio || 1, 2);
      const targetW = Math.max(1, Math.floor(rect.width * dpr));
      const targetH = Math.max(1, Math.floor(rect.height * dpr));
      if (canvas.width !== targetW || canvas.height !== targetH) {
        canvas.width = targetW;
        canvas.height = targetH;
      }

      const cam = cameraRef.current;
      if (cam.animating) {
        cam.x += (cam.targetX - cam.x) * 0.16;
        cam.y += (cam.targetY - cam.y) * 0.16;
        cam.zoom += (cam.targetZoom - cam.zoom) * 0.16;
        if (
          Math.abs(cam.targetX - cam.x) < 0.4 &&
          Math.abs(cam.targetY - cam.y) < 0.4 &&
          Math.abs(cam.targetZoom - cam.zoom) < 0.003
        ) {
          cam.x = cam.targetX;
          cam.y = cam.targetY;
          cam.zoom = cam.targetZoom;
          cam.animating = false;
        }
      }

      stepPhysics();

      const ctx = canvas.getContext('2d');
      if (!ctx) return;
      ctx.save();
      ctx.scale(dpr, dpr);

      const {
        data: currentData,
        palette: pal,
        lens: currentLens,
        graphLayer: currentLayer,
        searchQuery: rawQuery,
        selected: sel,
        hovered: hov,
        neighborhoodOnly: isRadial,
        neighborhoodCenter: egoId,
        minimapOpen: showMini,
      } = latestPropsRef.current;
      const { focusSets: fSets, layerFocusSets: lSets } = focusSetsRef.current;

      const width = rect.width;
      const height = rect.height;

      // 1. Calm Obsidian / Botanical Studio Background
      const bgGrad = ctx.createRadialGradient(
        width * 0.5,
        height * 0.44,
        40,
        width * 0.5,
        height * 0.5,
        Math.max(width, height) * 0.78,
      );
      bgGrad.addColorStop(0, pal.canvasBgSecondary);
      bgGrad.addColorStop(1, pal.canvasBg);
      ctx.fillStyle = bgGrad;
      ctx.fillRect(0, 0, width, height);

      // Whisper-subtle architectural dot matrix
      const gridStep = 40 * cam.zoom;
      if (gridStep >= 12) {
        ctx.fillStyle = pal.gridDot;
        const offsetX = ((cam.x % gridStep) + gridStep) % gridStep;
        const offsetY = ((cam.y % gridStep) + gridStep) % gridStep;
        for (let gx = offsetX; gx < width; gx += gridStep) {
          for (let gy = offsetY; gy < height; gy += gridStep) {
            ctx.fillRect(gx, gy, 1.2, 1.2);
          }
        }
      }

      ctx.save();
      ctx.translate(cam.x, cam.y);
      ctx.scale(cam.zoom, cam.zoom);

      const nodes = simNodesRef.current;
      const edges = simEdgesRef.current;
      const nodeMap = new Map(nodes.map(n => [n.id, n]));
      const activeFocus = hov ?? sel;
      const query = rawQuery.trim().toLowerCase();
      const searchMatches = new Set(
        query ? nodes.filter(n => nodeSearchHaystack(n.meta.raw).includes(query)).map(n => n.id) : [],
      );

      // 2. Soft Organic Scene Nebula Backdrops OR Radial Ego Rings
      if (isRadial && egoId) {
        const rings = radialRingsRef.current;
        const centerSim = nodeMap.get(egoId);
        const cx = centerSim?.x ?? 0;
        const cy = centerSim?.y ?? 0;

        const maxOrbit = (rings[rings.length - 1]?.radius ?? 220) + 80;
        const heroGrad = ctx.createRadialGradient(cx, cy, 8, cx, cy, maxOrbit);
        heroGrad.addColorStop(0, hexToRgba(pal.focus, pal.isDark ? 0.1 : 0.08));
        heroGrad.addColorStop(0.6, hexToRgba(pal.focus, pal.isDark ? 0.03 : 0.02));
        heroGrad.addColorStop(1, hexToRgba(pal.focus, 0));
        ctx.fillStyle = heroGrad;
        ctx.beginPath();
        ctx.arc(cx, cy, maxOrbit, 0, Math.PI * 2);
        ctx.fill();

        rings.forEach((ring, idx) => {
          ctx.save();
          ctx.beginPath();
          ctx.arc(cx, cy, ring.radius, 0, Math.PI * 2);
          ctx.setLineDash(idx === 0 ? [4, 5] : [2, 6]);
          ctx.strokeStyle = hexToRgba(pal.focus, pal.isDark ? 0.28 - idx * 0.06 : 0.26 - idx * 0.06);
          ctx.lineWidth = 1.1;
          ctx.stroke();
          ctx.setLineDash([]);

          const caption = `${ring.label} · ${ring.count}`;
          ctx.font = '500 10.5px Inter, "PingFang SC", "Microsoft YaHei", sans-serif';
          const tw = ctx.measureText(caption).width;
          const pw = tw + 14;
          const ph = 18;
          drawRoundedPill(ctx, cx - pw / 2, cy - ring.radius - ph / 2, pw, ph, 9);
          ctx.fillStyle = pal.labelBg;
          ctx.fill();
          ctx.strokeStyle = hexToRgba(pal.focus, 0.24);
          ctx.lineWidth = 0.85;
          ctx.stroke();
          ctx.fillStyle = pal.mutedText;
          ctx.textAlign = 'center';
          ctx.textBaseline = 'middle';
          ctx.fillText(caption, cx, cy - ring.radius);
          ctx.restore();
        });
      } else {
        // Real business scene clusters: ultra-soft radial nebula cloud (NO harsh dashed potato box!)
        currentData.clusters.forEach(cluster => {
          const members = cluster.nodeIds.map(id => nodeMap.get(id)).filter((n): n is SimNode => Boolean(n));
          if (!members.length) return;

          // Isolated global rules get a calm, minimal subtle shelf divider instead of a giant gray blob
          if (cluster.isIsolatedGroup) {
            let minX = Infinity;
            let maxX = -Infinity;
            let minY = Infinity;
            let maxY = -Infinity;
            members.forEach(m => {
              minX = Math.min(minX, m.x - 24);
              maxX = Math.max(maxX, m.x + 24);
              minY = Math.min(minY, m.y - 20);
              maxY = Math.max(maxY, m.y + 20);
            });
            const cx = (minX + maxX) / 2;
            const shelfW = Math.max(180, maxX - minX + 30);
            const shelfH = maxY - minY + 26;
            ctx.save();
            ctx.globalAlpha = activeFocus ? 0.35 : 0.82;
            drawRoundedPill(ctx, cx - shelfW / 2, minY - 14, shelfW, shelfH, 14);
            ctx.fillStyle = pal.isDark ? 'rgba(255, 255, 255, 0.018)' : 'rgba(38, 56, 51, 0.025)';
            ctx.fill();
            ctx.strokeStyle = pal.isDark ? 'rgba(255, 255, 255, 0.06)' : 'rgba(38, 56, 51, 0.08)';
            ctx.lineWidth = 0.9;
            ctx.stroke();

            ctx.font = '500 10.5px Inter, "PingFang SC", "Microsoft YaHei", sans-serif';
            ctx.fillStyle = pal.mutedText;
            ctx.textAlign = 'center';
            ctx.textBaseline = 'bottom';
            ctx.fillText(`${cluster.label} · ${members.length}`, cx, minY - 19);
            ctx.restore();
            return;
          }

          if (members.length < 2) return;
          const clusterColor = resolveClusterColor(cluster.index, cluster.isManual, pal);
          const hasFocusedMember = activeFocus ? members.some(m => fSets.nodeIds.has(m.id)) : true;
          const hullDim = activeFocus && !hasFocusedMember ? 0.28 : 1;

          const perimeter: Point2D[] = [];
          members.forEach(m => {
            const pad = m.meta.radius + (m.meta.isSatellite ? 26 : 38);
            for (let k = 0; k < 10; k += 1) {
              const ang = (k / 10) * Math.PI * 2;
              perimeter.push({ x: m.x + Math.cos(ang) * pad, y: m.y + Math.sin(ang) * pad });
            }
          });
          const hull = computeConvexHull(perimeter);
          if (hull.length < 3) return;

          let cx = 0;
          let cy = 0;
          let topPoint = hull[0];
          hull.forEach(pt => {
            cx += pt.x;
            cy += pt.y;
            if (pt.y < topPoint.y) topPoint = pt;
          });
          cx /= hull.length;
          cy /= hull.length;

          const maxR = Math.max(...hull.map(pt => Math.hypot(pt.x - cx, pt.y - cy)), 90);

          ctx.save();
          ctx.globalAlpha = hullDim;

          // Layer 1: Wide soft ambient nebula glow fading seamlessly into canvas
          const nebulaGrad = ctx.createRadialGradient(cx, cy, maxR * 0.08, cx, cy, maxR * 1.18);
          const nebulaPeak = currentLens === 'scene' ? (pal.isDark ? 0.11 : 0.09) : pal.isDark ? 0.065 : 0.055;
          nebulaGrad.addColorStop(0, hexToRgba(clusterColor, nebulaPeak));
          nebulaGrad.addColorStop(0.65, hexToRgba(clusterColor, nebulaPeak * 0.42));
          nebulaGrad.addColorStop(1, hexToRgba(clusterColor, 0));
          ctx.fillStyle = nebulaGrad;
          ctx.beginPath();
          ctx.arc(cx, cy, maxR * 1.18, 0, Math.PI * 2);
          ctx.fill();

          // Layer 2: Soft organic hull wash + ultra-subtle solid hairline (no harsh dashed box)
          drawSmoothClosedHull(ctx, hull);
          ctx.fillStyle = hexToRgba(
            clusterColor,
            currentLens === 'scene' ? (pal.isDark ? 0.06 : 0.05) : pal.isDark ? 0.036 : 0.032,
          );
          ctx.fill();
          ctx.strokeStyle = hexToRgba(clusterColor, pal.isDark ? 0.14 : 0.16);
          ctx.lineWidth = 1;
          ctx.stroke();

          // Restrained editorial cluster title floating above the nebula
          if (cam.zoom > 0.25) {
            const titleText = `${cluster.label}  ·  ${members.length}`;
            ctx.font = '600 11.5px Inter, "PingFang SC", "Microsoft YaHei", sans-serif';
            const tw = ctx.measureText(titleText).width;
            const dotX = topPoint.x - tw / 2 - 9;
            const titleY = topPoint.y - 14;
            ctx.beginPath();
            ctx.arc(dotX, titleY, 3, 0, Math.PI * 2);
            ctx.fillStyle = hexToRgba(clusterColor, 0.85);
            ctx.fill();
            ctx.fillStyle = hexToRgba(clusterColor, pal.isDark ? 0.88 : 0.9);
            ctx.textAlign = 'center';
            ctx.textBaseline = 'middle';
            ctx.fillText(titleText, topPoint.x + 3, titleY);
          }
          ctx.restore();
        });
      }

      // 3. Whisper-Quiet Resting Edges → Illuminated Interactive Edges
      const edgeLabelsToDraw: Array<{ text: string; x: number; y: number; color: string }> = [];

      edges.forEach(edge => {
        const geom = edgeGeometry(edge);
        const color = resolveEdgeColor(edge.meta, currentLens, pal);
        const isHighlighted = activeFocus
          ? fSets.edgeIds.has(edge.meta.id)
          : currentLayer === 'all' || lSets.edgeIds.has(edge.meta.id);
        const isSelectedEdge = sel?.kind === 'edge' && sel.value.id === edge.meta.id;
        const isHoveredEdge = hov?.kind === 'edge' && hov.value.id === edge.meta.id;
        const isActiveEdge = isSelectedEdge || isHoveredEdge || (Boolean(activeFocus) && isHighlighted);

        ctx.save();
        ctx.strokeStyle = color;
        if (isSelectedEdge || isHoveredEdge) {
          ctx.lineWidth = 2.2;
          ctx.globalAlpha = 0.95;
        } else if (Boolean(activeFocus) && isHighlighted) {
          ctx.lineWidth = 1.65;
          ctx.globalAlpha = 0.86;
        } else if (!isHighlighted) {
          ctx.lineWidth = 0.7;
          ctx.globalAlpha = 0.06;
        } else {
          // Quiet resting skeleton — clean, refined, zero laser clutter!
          ctx.lineWidth = edge.meta.isSatelliteTether ? 0.72 : edge.meta.isCrossCluster ? 1.15 : 0.92;
          ctx.globalAlpha =
            edge.meta.lineStyle === 'dotted'
              ? 0.14
              : edge.meta.isSatelliteTether
                ? 0.17
                : edge.meta.isCrossCluster
                  ? 0.36
                  : 0.28;
        }

        if (edge.meta.lineStyle === 'dotted') ctx.setLineDash([2, 4]);
        else if (edge.meta.lineStyle === 'dashed') ctx.setLineDash(isActiveEdge ? [5, 3.5] : [3, 3.5]);

        ctx.beginPath();
        if (geom.isLoop) {
          ctx.moveTo(geom.sx + geom.r * 0.55, geom.sy - geom.r * 0.78);
          ctx.bezierCurveTo(
            geom.sx + geom.loop,
            geom.sy - geom.loop * 1.5,
            geom.sx - geom.loop,
            geom.sy - geom.loop * 1.5,
            geom.sx - geom.r * 0.55,
            geom.sy - geom.r * 0.78,
          );
        } else {
          ctx.moveTo(geom.sx, geom.sy);
          ctx.quadraticCurveTo(geom.cx, geom.cy, geom.tx, geom.ty);
        }
        ctx.stroke();
        ctx.setLineDash([]);

        // Show crisp arrowheads ONLY when focused/hovered or in Radial Ego Focus (keeps resting hubs clean!)
        if (!geom.isLoop && (isActiveEdge || isRadial)) {
          const angle = Math.atan2(geom.ty - geom.cy, geom.tx - geom.cx);
          const arrowLen = isActiveEdge ? 7.5 : 6;
          ctx.beginPath();
          ctx.moveTo(geom.tx, geom.ty);
          ctx.lineTo(geom.tx - arrowLen * Math.cos(angle - 0.35), geom.ty - arrowLen * Math.sin(angle - 0.35));
          ctx.lineTo(geom.tx - arrowLen * Math.cos(angle + 0.35), geom.ty - arrowLen * Math.sin(angle + 0.35));
          ctx.closePath();
          ctx.fillStyle = color;
          ctx.fill();
        }

        // Restrained flowing light droplets on focused/radial/cross-scene bridge edges
        if (
          !geom.isLoop &&
          (isActiveEdge || isRadial || (edge.meta.raw.type === 'cross_scene_join' && isHighlighted))
        ) {
          const speed = isActiveEdge ? 0.52 : 0.28;
          const phaseBase = (tSec * speed + (edge.meta.id.charCodeAt(0) % 7) * 0.14) % 1;
          const u = phaseBase;
          const inv = 1 - u;
          const px = inv * inv * geom.sx + 2 * inv * u * geom.cx + u * u * geom.tx;
          const py = inv * inv * geom.sy + 2 * inv * u * geom.cy + u * u * geom.ty;
          ctx.beginPath();
          ctx.arc(px, py, isActiveEdge ? 2.5 : 1.9, 0, Math.PI * 2);
          ctx.fillStyle = mixHex(color, '#ffffff', 0.38);
          ctx.fill();
        }

        if (isHighlighted && (Boolean(activeFocus) || isRadial) && edge.meta.label) {
          edgeLabelsToDraw.push({ text: edge.meta.label, x: geom.labelX, y: geom.labelY, color });
        }
        ctx.restore();
      });

      // 4. Refined Architectural Nodes (Dark-Core + Luminous Rim in Dark; Satin Mineral in Light)
      const labelsToDraw: Array<{
        node: SimNode;
        priority: number;
        text: string;
        accent: string;
        asPill: boolean;
      }> = [];

      nodes.forEach(node => {
        const isEgoHero = isRadial && egoId === node.id;
        const isSelected = sel?.kind === 'node' && sel.value.id === node.id;
        const isHovered = hov?.kind === 'node' && hov.value.id === node.id;
        const isSearchMatch = searchMatches.has(node.id);
        const isHighlighted = activeFocus
          ? fSets.nodeIds.has(node.id)
          : currentLayer === 'all' || lSets.nodeIds.has(node.id);
        const isDimmed = Boolean(
          (activeFocus ? !isHighlighted : currentLayer !== 'all' && !lSets.nodeIds.has(node.id)) ||
            (searchMatches.size > 0 && !isSearchMatch),
        );

        const visual = resolveNodeVisual(node.meta, currentLens, pal);
        const r = node.meta.radius * (isEgoHero ? 1.32 : isHovered || isSelected ? 1.15 : 1);
        const isProminent = !node.meta.isSatellite;

        ctx.save();
        ctx.globalAlpha = isDimmed ? 0.18 : 1;

        // Governance breathing pending halo
        if (visual.pulsePending) {
          const pulse = 0.5 + 0.5 * Math.sin(tSec * 3.1 + node.x * 0.02);
          ctx.beginPath();
          ctx.arc(node.x, node.y, r + 4 + pulse * 3.5, 0, Math.PI * 2);
          ctx.strokeStyle = hexToRgba(pal.reviewPending, 0.3 + pulse * 0.38);
          ctx.lineWidth = 1.4;
          ctx.stroke();
        }

        // Scene lens multi-scene bridge halo
        if (visual.bridgeHalo) {
          ctx.beginPath();
          ctx.arc(node.x, node.y, r + 5, 0, Math.PI * 2);
          ctx.setLineDash([3, 3]);
          ctx.strokeStyle = pal.bridgeAccent;
          ctx.lineWidth = 1.4;
          ctx.stroke();
          ctx.setLineDash([]);
        }

        // Focus / Hover / Search restrained soft aura
        if (isSelected || isHovered || isSearchMatch || isEgoHero) {
          const auraColor = isSearchMatch ? pal.warning : visual.fill;
          ctx.beginPath();
          ctx.arc(node.x, node.y, r + 6, 0, Math.PI * 2);
          ctx.fillStyle = hexToRgba(auraColor, pal.isDark ? 0.18 : 0.12);
          ctx.fill();
          ctx.strokeStyle = hexToRgba(auraColor, 0.72);
          ctx.lineWidth = 1.3;
          ctx.stroke();
        }

        // Node body: restrained editorial styling (NO glossy candy jelly, NO cartoon icons!)
        traceNodeShape(ctx, node.meta.raw.type, node.x, node.y, r);

        if (pal.isDark) {
          if (isProminent) {
            // Obsidian dark-core + subtle inner radial depth + luminous muted rim
            const coreGrad = ctx.createRadialGradient(node.x, node.y, r * 0.1, node.x, node.y, r * 1.1);
            coreGrad.addColorStop(0, mixHex('#161922', visual.fill, 0.42));
            coreGrad.addColorStop(1, mixHex('#141720', visual.fill, 0.2));
            ctx.fillStyle = coreGrad;
            ctx.shadowColor = hexToRgba(visual.fill, isSelected || isHovered ? 0.42 : 0.18);
            ctx.shadowBlur = isSelected || isHovered ? 14 : 6;
            ctx.fill();
            ctx.shadowBlur = 0;

            ctx.strokeStyle = isSelected || isHovered ? mixHex(visual.fill, '#ffffff', 0.42) : visual.fill;
            ctx.lineWidth = isSelected || isHovered ? 2 : 1.55;
            ctx.stroke();

            // Subtle quiet nucleus dot on scene anchors & high-degree hubs
            if (node.meta.raw.type === 'scene' || node.meta.degree >= 6) {
              ctx.beginPath();
              ctx.arc(node.x, node.y, Math.max(2.2, r * 0.24), 0, Math.PI * 2);
              ctx.fillStyle = mixHex(visual.fill, '#ffffff', 0.32);
              ctx.fill();
            }
          } else {
            // Compact delicate muted satellite gem
            ctx.fillStyle = mixHex('#181b24', visual.fill, isSelected || isHovered ? 0.92 : 0.68);
            ctx.fill();
            ctx.strokeStyle =
              isSelected || isHovered ? mixHex(visual.fill, '#ffffff', 0.4) : hexToRgba(visual.fill, 0.85);
            ctx.lineWidth = isSelected || isHovered ? 1.5 : 0.9;
            ctx.stroke();
          }
        } else {
          if (isProminent) {
            // Light mode: crisp porcelain-tinted interior + rich mineral border
            ctx.fillStyle = mixHex('#ffffff', visual.fill, 0.15);
            ctx.shadowColor = 'rgba(24, 48, 42, 0.12)';
            ctx.shadowBlur = isSelected || isHovered ? 12 : 5;
            ctx.shadowOffsetY = 1.5;
            ctx.fill();
            ctx.shadowBlur = 0;
            ctx.shadowOffsetY = 0;

            ctx.strokeStyle = visual.fill;
            ctx.lineWidth = isSelected || isHovered ? 2.2 : 1.7;
            ctx.stroke();

            if (node.meta.raw.type === 'scene' || node.meta.degree >= 6) {
              ctx.beginPath();
              ctx.arc(node.x, node.y, Math.max(2.2, r * 0.24), 0, Math.PI * 2);
              ctx.fillStyle = visual.fill;
              ctx.fill();
            }
          } else {
            // Light mode satellite: clean muted solid dot with subtle white separation rim
            ctx.fillStyle = hexToRgba(visual.fill, isSelected || isHovered ? 0.96 : 0.78);
            ctx.fill();
            ctx.strokeStyle = '#ffffff';
            ctx.lineWidth = 1.1;
            ctx.stroke();
          }
        }

        ctx.restore();

        // Label eligibility: always expose core business entities/scenes/metrics; satellites on hover/focus/zoom
        const isActiveNode = isSelected || isHovered || isSearchMatch || isEgoHero;
        const showLabel =
          isActiveNode ||
          isRadial ||
          (Boolean(activeFocus) && isHighlighted) ||
          node.meta.raw.type === 'scene' ||
          node.meta.raw.type === 'entity' ||
          node.meta.raw.type === 'metric' ||
          cam.zoom >= 1.25;

        if (showLabel && !isDimmed) {
          const priority =
            (isActiveNode ? 1000 : 0) +
            (Boolean(activeFocus) && isHighlighted ? 500 : 0) +
            (node.meta.raw.type === 'scene' ? 350 : 0) +
            (node.meta.raw.type === 'entity' ? 200 : 0) +
            (node.meta.raw.type === 'metric' ? 160 : 0) +
            node.meta.degree * 12;
          labelsToDraw.push({
            node,
            priority,
            text: node.meta.label,
            accent: visual.fill,
            asPill: isActiveNode || (Boolean(activeFocus) && isHighlighted && node.meta.isSatellite),
          });
        }
      });

      // 5. Edge Labels (focused / radial only)
      edgeLabelsToDraw.slice(0, 20).forEach(lbl => {
        ctx.save();
        ctx.font = '500 10px Inter, "PingFang SC", "Microsoft YaHei", sans-serif';
        const tw = ctx.measureText(lbl.text).width;
        const pw = tw + 10;
        const ph = 17;
        drawRoundedPill(ctx, lbl.x - pw / 2, lbl.y - ph / 2, pw, ph, 5);
        ctx.fillStyle = pal.labelBg;
        ctx.fill();
        ctx.strokeStyle = hexToRgba(lbl.color, 0.35);
        ctx.lineWidth = 0.85;
        ctx.stroke();
        ctx.fillStyle = pal.labelText;
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.fillText(lbl.text, lbl.x, lbl.y);
        ctx.restore();
      });

      // 6. Lightweight Editorial Labels (borderless halo text in overview; crisp pill when focused)
      labelsToDraw.sort((a, b) => b.priority - a.priority);
      const occupiedBoxes: Array<{ x1: number; y1: number; x2: number; y2: number }> = [];
      labelsToDraw.forEach(({ node, priority, text, accent, asPill }) => {
        const display = text.length > 18 ? `${text.slice(0, 17)}…` : text;
        const isSceneOrHub = node.meta.raw.type === 'scene' || node.meta.degree >= 6;
        ctx.font = `${isSceneOrHub || asPill ? 600 : 500} ${node.meta.isSatellite && !asPill ? 10.5 : 11.5}px Inter, "PingFang SC", "Microsoft YaHei", sans-serif`;
        const tw = ctx.measureText(display).width;
        const pw = tw + (asPill ? 14 : 6);
        const ph = asPill ? 20 : 16;
        const isEgoHero = isRadial && egoId === node.id;
        const yOff = node.meta.radius * (isEgoHero ? 1.32 : 1) + 6;
        const x1 = node.x - pw / 2;
        const y1 = node.y + yOff;
        const x2 = x1 + pw;
        const y2 = y1 + ph;

        if (priority < 850) {
          const overlaps = occupiedBoxes.some(
            box => !(x2 < box.x1 - 4 || x1 > box.x2 + 4 || y2 < box.y1 - 2 || y1 > box.y2 + 2),
          );
          if (overlaps) return;
        }
        occupiedBoxes.push({ x1, y1, x2, y2 });

        ctx.save();
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        if (asPill) {
          drawRoundedPill(ctx, x1, y1, pw, ph, 10);
          ctx.fillStyle = pal.labelBg;
          ctx.fill();
          ctx.strokeStyle = hexToRgba(accent, 0.65);
          ctx.lineWidth = 1.1;
          ctx.stroke();
          ctx.fillStyle = pal.labelText;
          ctx.fillText(display, node.x, y1 + ph / 2);
        } else {
          // Clean borderless typography with subtle background halo for crisp readability
          ctx.lineJoin = 'round';
          ctx.lineWidth = 3.2;
          ctx.strokeStyle = hexToRgba(pal.canvasBg, 0.88);
          ctx.strokeText(display, node.x, y1 + ph / 2);
          ctx.fillStyle = isSceneOrHub ? pal.labelText : hexToRgba(pal.labelText, pal.isDark ? 0.8 : 0.85);
          ctx.fillText(display, node.x, y1 + ph / 2);
        }
        ctx.restore();
      });

      ctx.restore();
      ctx.restore();

      // 7. Collapsible Minimap
      if (showMini && minimapRef.current && nodes.length > 0) {
        const mCanvas = minimapRef.current;
        const mw = 164;
        const mh = 112;
        if (mCanvas.width !== mw * dpr || mCanvas.height !== mh * dpr) {
          mCanvas.width = mw * dpr;
          mCanvas.height = mh * dpr;
        }
        const mctx = mCanvas.getContext('2d');
        if (mctx) {
          mctx.save();
          mctx.scale(dpr, dpr);
          mctx.clearRect(0, 0, mw, mh);

          let minX = Infinity;
          let maxX = -Infinity;
          let minY = Infinity;
          let maxY = -Infinity;
          nodes.forEach(n => {
            minX = Math.min(minX, n.x - 50);
            maxX = Math.max(maxX, n.x + 50);
            minY = Math.min(minY, n.y - 50);
            maxY = Math.max(maxY, n.y + 50);
          });
          const spanX = Math.max(200, maxX - minX);
          const spanY = Math.max(160, maxY - minY);
          const mScale = Math.min((mw - 16) / spanX, (mh - 16) / spanY);
          const offX = (mw - spanX * mScale) / 2 - minX * mScale;
          const offY = (mh - spanY * mScale) / 2 - minY * mScale;

          mctx.strokeStyle = pal.isDark ? 'rgba(255,255,255,0.09)' : 'rgba(38,56,51,0.1)';
          mctx.lineWidth = 0.65;
          mctx.beginPath();
          edges.forEach(e => {
            mctx.moveTo(e.source.x * mScale + offX, e.source.y * mScale + offY);
            mctx.lineTo(e.target.x * mScale + offX, e.target.y * mScale + offY);
          });
          mctx.stroke();

          nodes.forEach(n => {
            const vis = resolveNodeVisual(n.meta, currentLens, pal);
            mctx.beginPath();
            mctx.arc(
              n.x * mScale + offX,
              n.y * mScale + offY,
              n.meta.isSatellite ? 1.5 : Math.max(2.2, n.meta.radius * mScale * 0.9),
              0,
              Math.PI * 2,
            );
            mctx.fillStyle = vis.fill;
            mctx.fill();
          });

          const vx1 = (-cam.x / cam.zoom) * mScale + offX;
          const vy1 = (-cam.y / cam.zoom) * mScale + offY;
          const vw = (width / cam.zoom) * mScale;
          const vh = (height / cam.zoom) * mScale;
          mctx.strokeStyle = pal.focus;
          mctx.fillStyle = hexToRgba(pal.focus, 0.08);
          mctx.lineWidth = 1.1;
          mctx.fillRect(vx1, vy1, vw, vh);
          mctx.strokeRect(vx1, vy1, vw, vh);
          mctx.restore();
        }
      }

      rafId = window.requestAnimationFrame(drawFrame);
    };

    rafId = window.requestAnimationFrame(drawFrame);
    return () => window.cancelAnimationFrame(rafId);
  }, []);

  const clientToWorld = useCallback((clientX: number, clientY: number): Point2D => {
    const canvas = canvasRef.current;
    if (!canvas) return { x: 0, y: 0 };
    const rect = canvas.getBoundingClientRect();
    const cam = cameraRef.current;
    return {
      x: (clientX - rect.left - cam.x) / cam.zoom,
      y: (clientY - rect.top - cam.y) / cam.zoom,
    };
  }, []);

  const hitTest = useCallback(
    (worldX: number, worldY: number): { kind: 'node'; sim: SimNode } | { kind: 'edge'; edge: OntologyEdge } | null => {
      const nodes = simNodesRef.current;
      for (let i = nodes.length - 1; i >= 0; i -= 1) {
        const n = nodes[i];
        const hitR = Math.max(11, n.meta.radius + 6);
        if ((worldX - n.x) * (worldX - n.x) + (worldY - n.y) * (worldY - n.y) <= hitR * hitR) {
          return { kind: 'node', sim: n };
        }
      }
      const edges = simEdgesRef.current;
      const threshold = 7 / Math.max(0.45, cameraRef.current.zoom);
      for (let i = edges.length - 1; i >= 0; i -= 1) {
        const e = edges[i];
        const geom = edgeGeometry(e);
        if (geom.isLoop) continue;
        const d = pointToQuadDistance(worldX, worldY, geom.sx, geom.sy, geom.cx, geom.cy, geom.tx, geom.ty);
        if (d <= threshold) {
          return { kind: 'edge', edge: e.meta.raw };
        }
      }
      return null;
    },
    [],
  );

  const handlePointerDown = (event: React.PointerEvent<HTMLCanvasElement>) => {
    if (event.button !== 0) return;
    event.currentTarget.setPointerCapture(event.pointerId);
    const world = clientToWorld(event.clientX, event.clientY);
    const hit = hitTest(world.x, world.y);
    cameraRef.current.animating = false;

    if (hit?.kind === 'node') {
      dragStateRef.current = {
        mode: 'node',
        node: hit.sim,
        startClientX: event.clientX,
        startClientY: event.clientY,
        lastClientX: event.clientX,
        lastClientY: event.clientY,
        moved: false,
      };
      hit.sim.fx = hit.sim.x;
      hit.sim.fy = hit.sim.y;
      alphaRef.current = Math.max(alphaRef.current, 0.45);
    } else {
      dragStateRef.current = {
        mode: 'pan',
        startClientX: event.clientX,
        startClientY: event.clientY,
        lastClientX: event.clientX,
        lastClientY: event.clientY,
        moved: false,
      };
    }
  };

  const handlePointerMove = (event: React.PointerEvent<HTMLCanvasElement>) => {
    const drag = dragStateRef.current;
    const world = clientToWorld(event.clientX, event.clientY);

    if (drag.mode === 'node' && drag.node) {
      const distMoved = Math.hypot(event.clientX - drag.startClientX, event.clientY - drag.startClientY);
      if (distMoved > 3) drag.moved = true;
      drag.node.fx = world.x;
      drag.node.fy = world.y;
      drag.node.x = world.x;
      drag.node.y = world.y;
      alphaRef.current = Math.max(alphaRef.current, 0.42);
      return;
    }

    if (drag.mode === 'pan') {
      const dx = event.clientX - drag.lastClientX;
      const dy = event.clientY - drag.lastClientY;
      if (Math.hypot(event.clientX - drag.startClientX, event.clientY - drag.startClientY) > 3) {
        drag.moved = true;
      }
      cameraRef.current.x += dx;
      cameraRef.current.y += dy;
      cameraRef.current.targetX = cameraRef.current.x;
      cameraRef.current.targetY = cameraRef.current.y;
      drag.lastClientX = event.clientX;
      drag.lastClientY = event.clientY;
      return;
    }

    const hit = hitTest(world.x, world.y);
    if (canvasRef.current) {
      canvasRef.current.style.cursor = hit ? 'pointer' : 'grab';
    }
    if (hit?.kind === 'node') {
      if (hovered?.kind !== 'node' || hovered.value.id !== hit.sim.id) {
        onHover({ kind: 'node', value: hit.sim.meta.raw });
      }
    } else if (hit?.kind === 'edge') {
      if (hovered?.kind !== 'edge' || hovered.value.id !== hit.edge.id) {
        onHover({ kind: 'edge', value: hit.edge });
      }
    } else if (hovered) {
      onHover(undefined);
    }
  };

  const handlePointerUp = (event: React.PointerEvent<HTMLCanvasElement>) => {
    const drag = dragStateRef.current;
    const world = clientToWorld(event.clientX, event.clientY);

    if (drag.mode === 'node' && drag.node) {
      if (!drag.moved) {
        onSelect({ kind: 'node', value: drag.node.meta.raw });
        if (!drag.node.meta.savedPos) {
          drag.node.fx = null;
          drag.node.fy = null;
        }
      } else {
        if (!pinOnDrag) {
          drag.node.fx = null;
          drag.node.fy = null;
        }
        onPositionsDirty(getPositions());
      }
    } else if (drag.mode === 'pan' && !drag.moved) {
      const hit = hitTest(world.x, world.y);
      if (hit?.kind === 'edge') {
        onSelect({ kind: 'edge', value: hit.edge });
      } else if (!hit) {
        onSelect(undefined);
        onHover(undefined);
      }
    }

    dragStateRef.current = {
      mode: 'none',
      startClientX: 0,
      startClientY: 0,
      lastClientX: 0,
      lastClientY: 0,
      moved: false,
    };
  };

  const handleDoubleClick = (event: React.MouseEvent<HTMLCanvasElement>) => {
    const world = clientToWorld(event.clientX, event.clientY);
    const hit = hitTest(world.x, world.y);
    if (hit?.kind === 'node') {
      onNodeDoubleClick(hit.sim.meta.raw);
    }
  };

  const handleWheel = useCallback((event: WheelEvent) => {
    event.preventDefault();
    const canvas = canvasRef.current;
    if (!canvas) return;
    const rect = canvas.getBoundingClientRect();
    const mx = event.clientX - rect.left;
    const my = event.clientY - rect.top;
    const cam = cameraRef.current;
    cam.animating = false;

    const factor = event.deltaY < 0 ? 1.12 : 1 / 1.12;
    const nextZoom = Math.max(0.18, Math.min(2.8, cam.zoom * factor));
    const ratio = nextZoom / cam.zoom;
    cam.x = mx - (mx - cam.x) * ratio;
    cam.y = my - (my - cam.y) * ratio;
    cam.zoom = nextZoom;
    cam.targetX = cam.x;
    cam.targetY = cam.y;
    cam.targetZoom = nextZoom;
    setZoomPercent(Math.round(nextZoom * 100));
  }, []);

  useEffect(() => {
    const canvas = canvasRef.current;
    if (!canvas) return;
    canvas.addEventListener('wheel', handleWheel, { passive: false });
    return () => canvas.removeEventListener('wheel', handleWheel);
  }, [handleWheel]);

  const zoomBy = (factor: number) => {
    const host = hostRef.current;
    if (!host) return;
    const rect = host.getBoundingClientRect();
    const cam = cameraRef.current;
    const nextZoom = Math.max(0.18, Math.min(2.8, cam.zoom * factor));
    const ratio = nextZoom / cam.zoom;
    cam.targetZoom = nextZoom;
    cam.targetX = rect.width / 2 - (rect.width / 2 - cam.x) * ratio;
    cam.targetY = rect.height / 2 - (rect.height / 2 - cam.y) * ratio;
    cam.animating = true;
    setZoomPercent(Math.round(nextZoom * 100));
  };

  const handleMinimapClick = (event: React.MouseEvent<HTMLCanvasElement>) => {
    const nodes = simNodesRef.current;
    const host = hostRef.current;
    if (!nodes.length || !host) return;
    const mRect = event.currentTarget.getBoundingClientRect();
    const mx = event.clientX - mRect.left;
    const my = event.clientY - mRect.top;

    let minX = Infinity;
    let maxX = -Infinity;
    let minY = Infinity;
    let maxY = -Infinity;
    nodes.forEach(n => {
      minX = Math.min(minX, n.x - 50);
      maxX = Math.max(maxX, n.x + 50);
      minY = Math.min(minY, n.y - 50);
      maxY = Math.max(maxY, n.y + 50);
    });
    const spanX = Math.max(200, maxX - minX);
    const spanY = Math.max(160, maxY - minY);
    const mScale = Math.min((mRect.width - 16) / spanX, (mRect.height - 16) / spanY);
    const offX = (mRect.width - spanX * mScale) / 2 - minX * mScale;
    const offY = (mRect.height - spanY * mScale) / 2 - minY * mScale;

    const worldX = (mx - offX) / mScale;
    const worldY = (my - offY) / mScale;
    const hostRect = host.getBoundingClientRect();
    const cam = cameraRef.current;
    cam.targetX = hostRect.width / 2 - worldX * cam.zoom;
    cam.targetY = hostRect.height / 2 - worldY * cam.zoom;
    cam.targetZoom = cam.zoom;
    cam.animating = true;
  };

  const physicsPopover = (
    <div className={styles.hudPopover}>
      <div className={styles.hudPopoverRow}>
        <span>引力 / 斥力场</span>
        <span>{Math.round(gravityStrength * 100)}%</span>
      </div>
      <Slider min={0.4} max={1.8} step={0.1} value={gravityStrength} onChange={value => setGravityStrength(value)} />
      <div className={styles.hudPopoverRow}>
        <span>场景星团聚合</span>
        <span>{Math.round(clusterPull * 100)}%</span>
      </div>
      <Slider min={0} max={2.2} step={0.1} value={clusterPull} onChange={value => setClusterPull(value)} />
      <div className={styles.hudPopoverSwitch}>
        <span>拖拽后固定节点</span>
        <Switch size='small' checked={pinOnDrag} onChange={setPinOnDrag} />
      </div>
      <Button size='small' block icon={<PushpinOutlined />} onClick={unpinAllNodes} className='mt-2'>
        解除所有节点固定
      </Button>
    </div>
  );

  return (
    <div ref={hostRef} className={styles.engineHost}>
      <canvas
        ref={canvasRef}
        className={styles.interactiveCanvas}
        onPointerDown={handlePointerDown}
        onPointerMove={handlePointerMove}
        onPointerUp={handlePointerUp}
        onPointerCancel={handlePointerUp}
        onPointerLeave={() => {
          if (dragStateRef.current.mode === 'none' && hovered) onHover(undefined);
        }}
        onDoubleClick={handleDoubleClick}
      />

      {/* Floating Bottom-Left Physics & Zoom HUD */}
      <div className={styles.floatingHud}>
        <Tooltip title={physicsRunning ? '暂停物理引力模拟' : '恢复物理引力模拟'}>
          <button
            type='button'
            className={`${styles.hudBtn} ${physicsRunning ? styles.hudBtnActive : ''}`}
            onClick={() => {
              setPhysicsRunning(prev => {
                if (!prev) alphaRef.current = Math.max(alphaRef.current, 0.52);
                return !prev;
              });
            }}
          >
            {physicsRunning ? <PauseCircleOutlined /> : <PlayCircleOutlined />}
            <span>{physicsRunning ? '引力运行' : '已冻结'}</span>
          </button>
        </Tooltip>

        <Popover trigger='click' placement='topLeft' content={physicsPopover}>
          <button type='button' className={styles.hudBtn}>
            <ControlOutlined />
            <span>物理参数</span>
          </button>
        </Popover>

        <span className={styles.hudDivider} />

        <div className={styles.hudZoomGroup}>
          <button type='button' aria-label='缩小' className={styles.hudIconBtn} onClick={() => zoomBy(0.84)}>
            <MinusOutlined />
          </button>
          <Tooltip title='点击适应画布'>
            <button type='button' className={styles.hudZoomLabel} onClick={() => fitView(true)}>
              {zoomPercent}%
            </button>
          </Tooltip>
          <button type='button' aria-label='放大' className={styles.hudIconBtn} onClick={() => zoomBy(1.18)}>
            <PlusOutlined />
          </button>
        </div>
      </div>

      {/* Collapsible Bottom-Right Minimap */}
      <div className={styles.minimapDock}>
        {minimapOpen && (
          <div className={styles.minimapCard}>
            <div className={styles.minimapHeader}>
              <span>导航缩略图</span>
              <button
                type='button'
                aria-label='适应画布'
                className={styles.minimapMiniBtn}
                onClick={() => fitView(true)}
              >
                <AimOutlined />
              </button>
            </div>
            <canvas ref={minimapRef} className={styles.minimapCanvas} onClick={handleMinimapClick} />
          </div>
        )}
        <Tooltip title={minimapOpen ? '收起缩略图' : '展开缩略图'} placement='left'>
          <button
            type='button'
            className={`${styles.hudBtn} ${minimapOpen ? styles.hudBtnActive : ''}`}
            onClick={() => setMinimapOpen(prev => !prev)}
          >
            <BorderOutlined />
            <span>缩略图</span>
          </button>
        </Tooltip>
      </div>
    </div>
  );
});

export default OntologyFlatGravityCanvas;
