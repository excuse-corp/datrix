import type { OntologyEdge, OntologyGraph, OntologyNode, OntologyReviewItem } from '@/utils/ontology';
import { useEffect, useState } from 'react';

export type OntologyLens = 'structure' | 'governance' | 'scene';
export type OntologyViewMode = 'spatial' | 'flat';
export type OntologyLayerKey = 'business_semantics' | 'analysis_explanations' | 'mapping_governance';
export type OntologyGraphLayerFilter = 'all' | OntologyLayerKey;

export type SelectedElement = { kind: 'node'; value: OntologyNode } | { kind: 'edge'; value: OntologyEdge };

export type OntologyEngineHandle = {
  fitView: () => void;
  focusNode: (nodeId: string) => void;
  focusEdge: (edgeId: string) => void;
  resetAutoLayout: () => void;
  getPositions: () => Record<string, { x: number; y: number }>;
};

export const OVERVIEW_NODE_LIMIT = 300;
export const OVERVIEW_EDGE_LIMIT = 1000;
export const NEIGHBORHOOD_NODE_LIMIT = 120;
export const NEIGHBORHOOD_EDGE_LIMIT = 300;
export const FLAT_LAYOUT_KEY = '__ontology_layout_flat__';
export const LAYERED_LAYOUT_KEY = '__ontology_layout_layered__';
export const ISOLATED_CLUSTER_ID = '__isolated__';
export const MANUAL_CLUSTER_ID = '__manual__';

export const LAYERS: ReadonlyArray<{ value: OntologyLayerKey; label: string; shortLabel: string; depth: number }> = [
  { value: 'business_semantics', label: '业务语义层', shortLabel: '业务语义', depth: 0 },
  { value: 'analysis_explanations', label: '分析解释层', shortLabel: '分析解释', depth: 1 },
  { value: 'mapping_governance', label: '映射治理层', shortLabel: '映射治理', depth: 2 },
] as const;

export const TYPE_LABEL: Record<OntologyNode['type'], string> = {
  entity: '实体',
  metric: '指标',
  scene: '场景',
  rule: '澄清规则',
  analysis_dimension: '分析维度',
  analysis_path: '分析路径',
  analysis_rule: '分析规则',
};

export const EDGE_LABEL: Record<string, string> = {
  relation: '实体关系',
  belongs_to: '所属',
  provided_by: '场景提供',
  scene_binding: '场景绑定',
  cross_scene_join: '跨场景',
  clarification_rule: '澄清规则',
  metric_relation: '指标关系',
  attribute_reference: '属性引用',
  rule_reference: '规则引用',
};

export const ALL_NODE_TYPES = Object.keys(TYPE_LABEL) as OntologyNode['type'][];

export type OntologyThemePalette = {
  isDark: boolean;
  canvasBg: string;
  canvasBgSecondary: string;
  gridDot: string;
  surface: string;
  labelBg: string;
  labelBorder: string;
  labelText: string;
  mutedText: string;
  focus: string;
  warning: string;
  bridgeAccent: string;
  nodeTypeColors: Record<OntologyNode['type'], string>;
  edgeTypeColors: Record<string, string>;
  defaultEdge: string;
  referenceEdge: string;
  reviewConfirmed: string;
  reviewPending: string;
  reviewRejected: string;
  reviewNeutral: string;
  layerAccents: Record<OntologyLayerKey, string>;
  scenePalette: string[];
};

/* Low-saturation editorial mineral palette (Light Studio) */
const LIGHT_PALETTE: OntologyThemePalette = {
  isDark: false,
  canvasBg: '#f5f8f6',
  canvasBgSecondary: '#eef4f1',
  gridDot: 'rgba(63, 98, 88, 0.11)',
  surface: '#ffffff',
  labelBg: 'rgba(255, 255, 255, 0.92)',
  labelBorder: 'rgba(38, 56, 51, 0.14)',
  labelText: '#243530',
  mutedText: '#687f78',
  focus: '#3f8578',
  warning: '#b38b4d',
  bridgeAccent: '#b88f52',
  nodeTypeColors: {
    entity: '#54779c',
    metric: '#47867a',
    scene: '#ad8958',
    rule: '#a3726e',
    analysis_dimension: '#7e76a3',
    analysis_path: '#6b7e9e',
    analysis_rule: '#8b79a0',
  },
  edgeTypeColors: {
    relation: '#869992',
    belongs_to: '#6c87a6',
    provided_by: '#5d9187',
    scene_binding: '#ab9068',
    cross_scene_join: '#a87c78',
    clarification_rule: '#a37874',
    metric_relation: '#827aa3',
  },
  defaultEdge: '#8a9b95',
  referenceEdge: '#738c99',
  reviewConfirmed: '#47867a',
  reviewPending: '#b38b4d',
  reviewRejected: '#a66d72',
  reviewNeutral: '#8e9e98',
  layerAccents: {
    business_semantics: '#54779c',
    analysis_explanations: '#7e76a3',
    mapping_governance: '#47867a',
  },
  scenePalette: ['#54779c', '#47867a', '#ad8958', '#7e76a3', '#a3726e', '#59828f', '#8f7c60', '#697c9c'],
};

/* Low-saturation Morandi-Graphite palette (Dark Slate Obsidian) */
const DARK_PALETTE: OntologyThemePalette = {
  isDark: true,
  canvasBg: '#13151a',
  canvasBgSecondary: '#181b22',
  gridDot: 'rgba(255, 255, 255, 0.055)',
  surface: '#1f2127',
  labelBg: 'rgba(21, 23, 29, 0.9)',
  labelBorder: 'rgba(255, 255, 255, 0.12)',
  labelText: '#dce3ee',
  mutedText: '#8690a0',
  focus: '#8aaad1',
  warning: '#c4a26d',
  bridgeAccent: '#c7a774',
  nodeTypeColors: {
    entity: '#7494b8',
    metric: '#67a398',
    scene: '#c2a274',
    rule: '#b3817d',
    analysis_dimension: '#9289b3',
    analysis_path: '#8091b0',
    analysis_rule: '#9d8cb2',
  },
  edgeTypeColors: {
    relation: '#636e7f',
    belongs_to: '#6d87a6',
    provided_by: '#63948b',
    scene_binding: '#ad936b',
    cross_scene_join: '#ad827e',
    clarification_rule: '#a87f7c',
    metric_relation: '#867ea6',
  },
  defaultEdge: '#616c7d',
  referenceEdge: '#6d8494',
  reviewConfirmed: '#67a398',
  reviewPending: '#c2a274',
  reviewRejected: '#b37a80',
  reviewNeutral: '#667080',
  layerAccents: {
    business_semantics: '#7494b8',
    analysis_explanations: '#9289b3',
    mapping_governance: '#67a398',
  },
  scenePalette: ['#7494b8', '#67a398', '#c2a274', '#9289b3', '#b3817d', '#6e93a3', '#a69175', '#7e8fad'],
};

/* Low-saturation cool porcelain palette (Light Slate-Light Workbench) */
const SLATE_LIGHT_PALETTE: OntologyThemePalette = {
  ...LIGHT_PALETTE,
  canvasBg: '#f8f9fb',
  canvasBgSecondary: '#ffffff',
  gridDot: 'rgba(15, 23, 42, 0.07)',
  surface: '#ffffff',
  labelBg: 'rgba(255, 255, 255, 0.94)',
  labelBorder: 'rgba(15, 23, 42, 0.12)',
  labelText: '#141923',
  mutedText: '#647084',
  focus: '#3e73c4',
  edgeTypeColors: {
    ...LIGHT_PALETTE.edgeTypeColors,
    relation: '#8390a3',
  },
  defaultEdge: '#8895a8',
};

export type OntologyThemeMode = 'light' | 'slate-light' | 'dark';

export function getOntologyThemePalette(themeMode: boolean | OntologyThemeMode): OntologyThemePalette {
  if (themeMode === true || themeMode === 'dark') return DARK_PALETTE;
  if (themeMode === 'slate-light') return SLATE_LIGHT_PALETTE;
  return LIGHT_PALETTE;
}

export function detectDarkTheme(): boolean {
  if (typeof document === 'undefined') return false;
  const html = document.documentElement;
  return (
    html.dataset.interfaceStyle === 'slate' ||
    html.classList.contains('dark') ||
    document.body.classList.contains('dark')
  );
}

export function detectOntologyThemeMode(): OntologyThemeMode {
  if (typeof document === 'undefined') return 'slate-light';
  if (detectDarkTheme()) return 'dark';
  const interfaceStyle = document.documentElement.dataset.interfaceStyle;
  if (interfaceStyle === 'slate-light' || !interfaceStyle) return 'slate-light';
  return 'light';
}

export function useOntologyThemePalette(): OntologyThemePalette {
  const [themeMode, setThemeMode] = useState<OntologyThemeMode>(() => detectOntologyThemeMode());

  useEffect(() => {
    const sync = () => setThemeMode(detectOntologyThemeMode());
    sync();
    window.addEventListener('dataman-interface-style-change', sync);
    const observer = new MutationObserver(sync);
    observer.observe(document.documentElement, {
      attributes: true,
      attributeFilter: ['class', 'data-interface-style'],
    });
    observer.observe(document.body, {
      attributes: true,
      attributeFilter: ['class'],
    });
    return () => {
      window.removeEventListener('dataman-interface-style-change', sync);
      observer.disconnect();
    };
  }, []);

  return getOntologyThemePalette(themeMode);
}

export function hexToRgba(hex: string, alpha: number): string {
  const normalized = hex.replace('#', '').trim();
  const full =
    normalized.length === 3
      ? normalized
          .split('')
          .map(ch => ch + ch)
          .join('')
      : normalized;
  if (full.length !== 6) return `rgba(128, 140, 160, ${alpha})`;
  const value = parseInt(full, 16);
  const r = (value >> 16) & 255;
  const g = (value >> 8) & 255;
  const b = value & 255;
  return `rgba(${r}, ${g}, ${b}, ${alpha})`;
}

export function mixHex(hexA: string, hexB: string, ratio: number): string {
  const parse = (hex: string) => {
    const clean = hex.replace('#', '');
    const full =
      clean.length === 3
        ? clean
            .split('')
            .map(c => c + c)
            .join('')
        : clean;
    const v = parseInt(full, 16);
    return [(v >> 16) & 255, (v >> 8) & 255, v & 255];
  };
  const [r1, g1, b1] = parse(hexA);
  const [r2, g2, b2] = parse(hexB);
  const t = Math.max(0, Math.min(1, ratio));
  const r = Math.round(r1 + (r2 - r1) * t);
  const g = Math.round(g1 + (g2 - g1) * t);
  const b = Math.round(b1 + (b2 - b1) * t);
  return `#${((1 << 24) + (r << 16) + (g << 8) + b).toString(16).slice(1)}`;
}

export function parsePosition(value: unknown): { x: number; y: number } | undefined {
  if (!value || typeof value !== 'object') return undefined;
  const candidate = value as { x?: unknown; y?: unknown };
  const x = Number(candidate.x);
  const y = Number(candidate.y);
  if (!Number.isFinite(x) || !Number.isFinite(y)) return undefined;
  return { x, y };
}

export function textValue(value: unknown, fallback = ''): string {
  if (value === null || value === undefined || value === '') return fallback;
  return String(value);
}

export function nodeLayer(type: OntologyNode['type']): OntologyLayerKey {
  if (type === 'scene') return 'mapping_governance';
  if (['rule', 'analysis_dimension', 'analysis_path', 'analysis_rule'].includes(type)) {
    return 'analysis_explanations';
  }
  return 'business_semantics';
}

export function nodeLayerIndex(layer: OntologyLayerKey): 0 | 1 | 2 {
  if (layer === 'business_semantics') return 0;
  if (layer === 'analysis_explanations') return 1;
  return 2;
}

export function isSatelliteNodeType(type: OntologyNode['type']): boolean {
  return type === 'rule' || type === 'analysis_dimension' || type === 'analysis_path' || type === 'analysis_rule';
}

export function edgeOrigin(edge: OntologyEdge): '属性引用' | '规则引用' | '显式关系' {
  if (edge.type === 'attribute_reference') return '属性引用';
  if (edge.type === 'rule_reference') return '规则引用';
  return '显式关系';
}

export function nodeSceneIds(node: OntologyNode): string[] {
  const provenance = node.provenance?.map(item => item.scene_id).filter(Boolean) ?? [];
  const sourceScene = textValue(node.data?.source_scene);
  const list = [...provenance, ...(sourceScene ? [sourceScene] : [])];
  if (node.type === 'scene') list.unshift(node.id);
  return Array.from(new Set(list.filter(Boolean)));
}

export function nodeSourceLabel(node: OntologyNode): string {
  const provenance = node.provenance?.map(item => item.scene_id).filter(Boolean) ?? [];
  const sourceScene = textValue(node.data?.source_scene);
  const sources = Array.from(new Set([...provenance, sourceScene].filter(Boolean)));
  return sources.length ? sources.join('、') : '人工维护';
}

export function nodeSearchHaystack(node: OntologyNode): string {
  return `${node.id} ${node.name} ${(node.aliases ?? []).join(' ')} ${node.description ?? ''}`.toLowerCase();
}

export function sortNodeForLayout(left: OntologyNode, right: OntologyNode): number {
  const leftScene = textValue(left.data?.source_scene) || left.provenance?.[0]?.scene_id || '';
  const rightScene = textValue(right.data?.source_scene) || right.provenance?.[0]?.scene_id || '';
  if (leftScene !== rightScene) return leftScene.localeCompare(rightScene);
  return (left.name || left.id).localeCompare(right.name || right.id);
}

export function buildSceneNodeIds(graph: OntologyGraph | undefined, scene: string | undefined): Set<string> {
  const ids = new Set<string>();
  if (!graph || !scene) return ids;
  ids.add(scene);
  graph.edges.forEach(edge => {
    if (edge.source === scene || edge.target === scene || edge.data?.source_scene === scene) {
      ids.add(edge.source);
      ids.add(edge.target);
    }
  });
  graph.nodes.forEach(node => {
    if (node.data?.source_scene === scene) ids.add(node.id);
  });
  // Include 2nd-hop analysis/rule nodes attached to entities inside this scene
  const firstHop = new Set(ids);
  graph.edges.forEach(edge => {
    if (firstHop.has(edge.source)) ids.add(edge.target);
    if (firstHop.has(edge.target)) ids.add(edge.source);
  });
  return ids;
}

/**
 * Distinct hierarchical visual sizing:
 * - Scene hubs & high-degree core entities stand out clearly
 * - Analysis dimensions / rules render as compact delicate satellites
 */
export function nodeVisualRadius(type: OntologyNode['type'], degree: number): number {
  const d = Math.max(0, degree);
  if (type === 'scene') return Math.min(18, 13 + Math.sqrt(d) * 1.15);
  if (type === 'entity') return Math.min(18, 8.8 + Math.sqrt(d) * 1.65);
  if (type === 'metric') return Math.min(13.5, 8.0 + Math.sqrt(d) * 1.15);
  // Satellite types (analysis_dimension, analysis_path, analysis_rule, rule)
  return Math.min(9.5, 5.4 + Math.sqrt(d) * 0.9);
}

export type PreparedOntologyNode = {
  id: string;
  raw: OntologyNode;
  label: string;
  layer: OntologyLayerKey;
  layerIndex: 0 | 1 | 2;
  degree: number;
  radius: number;
  isSatellite: boolean;
  isIsolated: boolean;
  anchorId?: string;
  clusterId: string;
  clusterLabel: string;
  clusterIndex: number;
  sceneIds: string[];
  isBridge: boolean;
  reviewStatus: string;
  reviewRequired: boolean;
  savedPos?: { x: number; y: number };
};

export type PreparedOntologyEdge = {
  id: string;
  raw: OntologyEdge;
  source: string;
  target: string;
  label: string;
  curveOffset: number;
  isCrossLayer: boolean;
  isCrossCluster: boolean;
  isSatelliteTether: boolean;
  reviewStatus: string;
  reviewRequired: boolean;
  lineStyle: 'solid' | 'dashed' | 'dotted';
};

export type PreparedCluster = {
  id: string;
  label: string;
  index: number;
  nodeIds: string[];
  isManual: boolean;
  isIsolatedGroup: boolean;
};

export type PreparedGraphData = {
  nodes: PreparedOntologyNode[];
  edges: PreparedOntologyEdge[];
  clusters: PreparedCluster[];
  visibleRawNodes: OntologyNode[];
  visibleRawEdges: OntologyEdge[];
  visibleNodeIds: Set<string>;
  visibleEdgeIds: Set<string>;
  visibleNodeCount: number;
  visibleEdgeCount: number;
  totalNodeCount: number;
  totalEdgeCount: number;
  hasSavedLayout: boolean;
};

export function prepareOntologyGraphData(params: {
  graph: OntologyGraph | undefined;
  layout: Record<string, unknown>;
  types: OntologyNode['type'][];
  scene: string | undefined;
  reviewItems: OntologyReviewItem[];
  focusNodeId?: string;
  neighborhoodOnly?: boolean;
  searchQuery?: string;
  pinnedNodeIds?: string[];
  pinnedEdgeId?: string;
}): PreparedGraphData {
  const {
    graph,
    layout,
    types,
    scene,
    reviewItems,
    focusNodeId,
    neighborhoodOnly = false,
    searchQuery = '',
    pinnedNodeIds: pinnedNodeIdsInput = [],
    pinnedEdgeId,
  } = params;

  if (!graph) {
    return {
      nodes: [],
      edges: [],
      clusters: [],
      visibleRawNodes: [],
      visibleRawEdges: [],
      visibleNodeIds: new Set(),
      visibleEdgeIds: new Set(),
      visibleNodeCount: 0,
      visibleEdgeCount: 0,
      totalNodeCount: 0,
      totalEdgeCount: 0,
      hasSavedLayout: false,
    };
  }

  const sceneNameMap = new Map<string, string>();
  graph.nodes.forEach(node => {
    if (node.type === 'scene') {
      sceneNameMap.set(node.id, node.name || node.id);
    }
  });

  const sceneNodeIds = buildSceneNodeIds(graph, scene);
  const filteredRawNodes = graph.nodes.filter(
    node => types.includes(node.type) && (!scene || sceneNodeIds.has(node.id)),
  );

  const neighborhoodIds = new Set<string>();
  if (focusNodeId && neighborhoodOnly) {
    neighborhoodIds.add(focusNodeId);
    graph.edges.forEach(edge => {
      if (edge.source === focusNodeId) neighborhoodIds.add(edge.target);
      if (edge.target === focusNodeId) neighborhoodIds.add(edge.source);
    });
  }

  const focusNodes =
    neighborhoodOnly && focusNodeId ? filteredRawNodes.filter(node => neighborhoodIds.has(node.id)) : filteredRawNodes;
  const candidateIds = new Set(focusNodes.map(node => node.id));
  const degreeByNode = new Map<string, number>();
  const pinnedNodeIds = new Set(pinnedNodeIdsInput);
  graph.edges.forEach(edge => {
    if (!candidateIds.has(edge.source) || !candidateIds.has(edge.target)) return;
    degreeByNode.set(edge.source, (degreeByNode.get(edge.source) ?? 0) + 1);
    degreeByNode.set(edge.target, (degreeByNode.get(edge.target) ?? 0) + 1);
  });

  const query = searchQuery.trim().toLowerCase();
  const nodeLimit = neighborhoodOnly ? NEIGHBORHOOD_NODE_LIMIT : OVERVIEW_NODE_LIMIT;
  const visibleRawNodes =
    focusNodes.length <= nodeLimit
      ? focusNodes
      : [...focusNodes]
          .sort((left, right) => {
            const pinnedOrder = Number(pinnedNodeIds.has(right.id)) - Number(pinnedNodeIds.has(left.id));
            const focusOrder = Number(right.id === focusNodeId) - Number(left.id === focusNodeId);
            const searchOrder =
              Number(query && nodeSearchHaystack(right).includes(query)) -
              Number(query && nodeSearchHaystack(left).includes(query));
            return (
              pinnedOrder ||
              focusOrder ||
              searchOrder ||
              (degreeByNode.get(right.id) ?? 0) - (degreeByNode.get(left.id) ?? 0) ||
              sortNodeForLayout(left, right)
            );
          })
          .slice(0, nodeLimit);

  const visibleNodeIds = new Set(visibleRawNodes.map(node => node.id));
  const availableEdges = graph.edges.filter(
    edge =>
      visibleNodeIds.has(edge.source) &&
      visibleNodeIds.has(edge.target) &&
      (!neighborhoodOnly || !focusNodeId || edge.source === focusNodeId || edge.target === focusNodeId),
  );

  const edgeLimit = neighborhoodOnly ? NEIGHBORHOOD_EDGE_LIMIT : OVERVIEW_EDGE_LIMIT;
  const visibleRawEdges =
    availableEdges.length <= edgeLimit
      ? availableEdges
      : [...availableEdges]
          .sort((left, right) => {
            const pinnedOrder = Number(right.id === pinnedEdgeId) - Number(left.id === pinnedEdgeId);
            const focusOrder =
              Number(right.source === focusNodeId || right.target === focusNodeId) -
              Number(left.source === focusNodeId || left.target === focusNodeId);
            const rightDegree = (degreeByNode.get(right.source) ?? 0) + (degreeByNode.get(right.target) ?? 0);
            const leftDegree = (degreeByNode.get(left.source) ?? 0) + (degreeByNode.get(left.target) ?? 0);
            return pinnedOrder || focusOrder || rightDegree - leftDegree || left.id.localeCompare(right.id);
          })
          .slice(0, edgeLimit);

  const visibleEdgeIds = new Set(visibleRawEdges.map(edge => edge.id));
  const visibleDegree = new Map<string, number>();
  const adjacency = new Map<string, string[]>();
  visibleRawNodes.forEach(n => adjacency.set(n.id, []));
  visibleRawEdges.forEach(edge => {
    visibleDegree.set(edge.source, (visibleDegree.get(edge.source) ?? 0) + 1);
    visibleDegree.set(edge.target, (visibleDegree.get(edge.target) ?? 0) + 1);
    if (edge.source !== edge.target) {
      adjacency.get(edge.source)?.push(edge.target);
      adjacency.get(edge.target)?.push(edge.source);
    }
  });

  const reviewByTarget = new Map(reviewItems.map(item => [`${item.target_type}:${item.target_id}`, item]));

  // Multi-hop scene ownership propagation so 2-hop analysis dimensions & rules join their parent scene cluster!
  const inferredSceneByNode = new Map<string, string[]>();
  const addSceneToNode = (nid: string, sid: string) => {
    const list = inferredSceneByNode.get(nid) ?? [];
    if (!list.includes(sid)) inferredSceneByNode.set(nid, [...list, sid]);
  };

  // Pass 0: Explicit node provenance / scene nodes
  visibleRawNodes.forEach(node => {
    nodeSceneIds(node).forEach(sid => addSceneToNode(node.id, sid));
  });

  // Pass 1: Direct scene edges & edge source_scene metadata
  visibleRawEdges.forEach(edge => {
    const edgeScene = textValue(edge.data?.source_scene);
    if (edgeScene) {
      addSceneToNode(edge.source, edgeScene);
      addSceneToNode(edge.target, edgeScene);
    }
    if (sceneNameMap.has(edge.source)) addSceneToNode(edge.target, edge.source);
    if (sceneNameMap.has(edge.target)) addSceneToNode(edge.source, edge.target);
  });

  // Pass 2..4: Multi-hop BFS propagation (e.g. analysis_dimension/rule -> entity -> scene)
  for (let hop = 0; hop < 3; hop += 1) {
    const updates = new Map<string, string[]>();
    visibleRawNodes.forEach(node => {
      if ((inferredSceneByNode.get(node.id)?.length ?? 0) > 0) return;
      const neighbors = adjacency.get(node.id) ?? [];
      if (!neighbors.length) return;
      const freq = new Map<string, number>();
      neighbors.forEach(otherId => {
        (inferredSceneByNode.get(otherId) ?? []).forEach(sid => {
          freq.set(sid, (freq.get(sid) ?? 0) + 1);
        });
      });
      if (freq.size > 0) {
        const ranked = Array.from(freq.entries())
          .sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))
          .map(([sid]) => sid);
        updates.set(node.id, ranked);
      }
    });
    if (!updates.size) break;
    updates.forEach((scenes, nid) => inferredSceneByNode.set(nid, scenes));
  }

  // Assign deterministic cluster buckets (keeping truly isolated unlinked nodes separate from real scene clusters)
  const clusterNodeIdsMap = new Map<string, string[]>();
  const clusterOfNode = new Map<string, string>();
  visibleRawNodes.forEach(node => {
    const scenes = inferredSceneByNode.get(node.id) ?? [];
    const deg = visibleDegree.get(node.id) ?? 0;
    const clusterId = scenes[0] || (deg === 0 ? ISOLATED_CLUSTER_ID : MANUAL_CLUSTER_ID);
    clusterOfNode.set(node.id, clusterId);
    const members = clusterNodeIdsMap.get(clusterId) ?? [];
    members.push(node.id);
    clusterNodeIdsMap.set(clusterId, members);
  });

  const sortedClusterIds = Array.from(clusterNodeIdsMap.keys()).sort((a, b) => {
    const specialRank = (id: string) => (id === ISOLATED_CLUSTER_ID ? 2 : id === MANUAL_CLUSTER_ID ? 1 : 0);
    const rankDiff = specialRank(a) - specialRank(b);
    if (rankDiff !== 0) return rankDiff;
    const sizeDiff = (clusterNodeIdsMap.get(b)?.length ?? 0) - (clusterNodeIdsMap.get(a)?.length ?? 0);
    return sizeDiff || a.localeCompare(b);
  });
  const clusterIndexMap = new Map(sortedClusterIds.map((id, idx) => [id, idx]));

  const clusters: PreparedCluster[] = sortedClusterIds.map((id, index) => ({
    id,
    label:
      id === ISOLATED_CLUSTER_ID
        ? '全局未关联规则'
        : id === MANUAL_CLUSTER_ID
          ? '核心共享 / 人工维护'
          : sceneNameMap.get(id) || id,
    index,
    nodeIds: clusterNodeIdsMap.get(id) ?? [],
    isManual: id === MANUAL_CLUSTER_ID || id === ISOLATED_CLUSTER_ID,
    isIsolatedGroup: id === ISOLATED_CLUSTER_ID,
  }));

  // Detect multi-scene bridges & identify primary hub anchor for satellite nodes
  const crossSceneIncident = new Set<string>();
  const neighborClusterSet = new Map<string, Set<string>>();
  visibleRawEdges.forEach(edge => {
    if (edge.type === 'cross_scene_join') {
      crossSceneIncident.add(edge.source);
      crossSceneIncident.add(edge.target);
    }
    const srcCluster = clusterOfNode.get(edge.source) || MANUAL_CLUSTER_ID;
    const tgtCluster = clusterOfNode.get(edge.target) || MANUAL_CLUSTER_ID;
    const isRealScene = (cid: string) => cid !== MANUAL_CLUSTER_ID && cid !== ISOLATED_CLUSTER_ID;
    if (srcCluster !== tgtCluster && isRealScene(srcCluster) && isRealScene(tgtCluster)) {
      const sSet = neighborClusterSet.get(edge.source) ?? new Set<string>([srcCluster]);
      sSet.add(tgtCluster);
      neighborClusterSet.set(edge.source, sSet);
      const tSet = neighborClusterSet.get(edge.target) ?? new Set<string>([tgtCluster]);
      tSet.add(srcCluster);
      neighborClusterSet.set(edge.target, tSet);
    }
  });

  const rawById = new Map(visibleRawNodes.map(n => [n.id, n]));

  let savedPositionCount = 0;
  const nodeMap = new Map<string, PreparedOntologyNode>();
  const nodes: PreparedOntologyNode[] = visibleRawNodes.map(node => {
    const savedPos = parsePosition(layout[node.id]);
    if (savedPos) savedPositionCount += 1;
    const layer = nodeLayer(node.type);
    const degree = visibleDegree.get(node.id) ?? 0;
    const scenes = inferredSceneByNode.get(node.id) ?? [];
    const clusterId = clusterOfNode.get(node.id) || MANUAL_CLUSTER_ID;
    const clusterIndex = clusterIndexMap.get(clusterId) ?? 0;
    const clusterLabel =
      clusterId === ISOLATED_CLUSTER_ID
        ? '全局未关联规则'
        : clusterId === MANUAL_CLUSTER_ID
          ? '核心共享 / 人工维护'
          : sceneNameMap.get(clusterId) || clusterId;
    const isBridge =
      scenes.length >= 2 || crossSceneIncident.has(node.id) || (neighborClusterSet.get(node.id)?.size ?? 0) >= 2;
    const review = reviewByTarget.get(`node:${node.id}`);
    const isSatellite = isSatelliteNodeType(node.type);
    const isIsolated = degree === 0 && clusterId === ISOLATED_CLUSTER_ID;

    // For satellite nodes, record their primary core anchor (highest-degree connected entity/metric/scene)
    let anchorId: string | undefined;
    if (isSatellite) {
      const nbrs = adjacency.get(node.id) ?? [];
      if (nbrs.length) {
        const best = [...nbrs].sort((a, b) => {
          const coreA = isSatelliteNodeType(rawById.get(a)?.type ?? 'rule') ? 0 : 1;
          const coreB = isSatelliteNodeType(rawById.get(b)?.type ?? 'rule') ? 0 : 1;
          return coreB - coreA || (visibleDegree.get(b) ?? 0) - (visibleDegree.get(a) ?? 0);
        })[0];
        anchorId = best;
      }
    }

    const prepared: PreparedOntologyNode = {
      id: node.id,
      raw: node,
      label: node.name || node.id,
      layer,
      layerIndex: nodeLayerIndex(layer),
      degree,
      radius: nodeVisualRadius(node.type, degree),
      isSatellite,
      isIsolated,
      anchorId,
      clusterId,
      clusterLabel,
      clusterIndex,
      sceneIds: scenes,
      isBridge,
      reviewStatus: review?.status ?? 'candidate',
      reviewRequired: review?.required ?? false,
      savedPos,
    };
    nodeMap.set(node.id, prepared);
    return prepared;
  });

  const edgeGroups = new Map<string, OntologyEdge[]>();
  visibleRawEdges.forEach(edge => {
    const key = JSON.stringify([edge.source, edge.target].sort());
    edgeGroups.set(key, [...(edgeGroups.get(key) ?? []), edge]);
  });

  const edges: PreparedOntologyEdge[] = visibleRawEdges.map(edge => {
    const pairKey = JSON.stringify([edge.source, edge.target].sort());
    const group = edgeGroups.get(pairKey) ?? [];
    const ordered = [...group].sort((a, b) => a.id.localeCompare(b.id));
    const idx = ordered.findIndex(item => item.id === edge.id);
    const rawOffset = (idx - (ordered.length - 1) / 2) * 32;
    const curveOffset = edge.source <= edge.target ? rawOffset : -rawOffset;
    const srcNode = nodeMap.get(edge.source);
    const tgtNode = nodeMap.get(edge.target);
    const review = reviewByTarget.get(`edge:${edge.id}`);
    const reviewStatus = String(review?.status ?? edge.data?.review_status ?? 'candidate');
    const reviewRequired = Boolean(review?.required ?? edge.data?.review_required);
    const isRuleRef = edge.type === 'rule_reference';
    const isAttrRef = edge.type === 'attribute_reference';
    const isCandidate = isRuleRef && reviewStatus !== 'confirmed';
    const isSatelliteTether = Boolean(srcNode?.isSatellite || tgtNode?.isSatellite);
    return {
      id: edge.id,
      raw: edge,
      source: edge.source,
      target: edge.target,
      label: edge.name || EDGE_LABEL[edge.type] || edge.type,
      curveOffset,
      isCrossLayer: Boolean(srcNode && tgtNode && srcNode.layer !== tgtNode.layer),
      isCrossCluster: Boolean(srcNode && tgtNode && srcNode.clusterId !== tgtNode.clusterId),
      isSatelliteTether,
      reviewStatus,
      reviewRequired,
      lineStyle: isCandidate ? 'dotted' : isAttrRef || isRuleRef ? 'dashed' : 'solid',
    };
  });

  return {
    nodes,
    edges,
    clusters,
    visibleRawNodes,
    visibleRawEdges,
    visibleNodeIds,
    visibleEdgeIds,
    visibleNodeCount: visibleRawNodes.length,
    visibleEdgeCount: visibleRawEdges.length,
    totalNodeCount: graph.nodes.length,
    totalEdgeCount: graph.edges.length,
    hasSavedLayout: Boolean(visibleRawNodes.length && savedPositionCount > 0),
  };
}

export function resolveClusterColor(clusterIndex: number, isManual: boolean, palette: OntologyThemePalette): string {
  if (isManual) return palette.isDark ? '#6c7686' : '#7b8f89';
  return palette.scenePalette[clusterIndex % palette.scenePalette.length];
}

export function resolveNodeVisual(
  node: PreparedOntologyNode,
  lens: OntologyLens,
  palette: OntologyThemePalette,
): {
  fill: string;
  rim: string;
  pulsePending: boolean;
  bridgeHalo: boolean;
} {
  if (lens === 'governance') {
    if (node.reviewStatus === 'confirmed') {
      return {
        fill: palette.reviewConfirmed,
        rim: mixHex(palette.reviewConfirmed, '#ffffff', 0.25),
        pulsePending: false,
        bridgeHalo: false,
      };
    }
    if (node.reviewStatus === 'rejected') {
      return {
        fill: palette.reviewRejected,
        rim: mixHex(palette.reviewRejected, '#ffffff', 0.22),
        pulsePending: false,
        bridgeHalo: false,
      };
    }
    if (node.reviewRequired) {
      return {
        fill: palette.reviewPending,
        rim: mixHex(palette.reviewPending, '#ffffff', 0.28),
        pulsePending: true,
        bridgeHalo: false,
      };
    }
    return {
      fill: palette.reviewNeutral,
      rim: mixHex(palette.reviewNeutral, '#ffffff', 0.2),
      pulsePending: false,
      bridgeHalo: false,
    };
  }

  if (lens === 'scene') {
    const isManual = node.clusterId === MANUAL_CLUSTER_ID || node.clusterId === ISOLATED_CLUSTER_ID;
    const clusterColor = resolveClusterColor(node.clusterIndex, isManual, palette);
    return {
      fill: clusterColor,
      rim: node.isBridge ? palette.bridgeAccent : mixHex(clusterColor, '#ffffff', 0.24),
      pulsePending: false,
      bridgeHalo: node.isBridge,
    };
  }

  const base = palette.nodeTypeColors[node.raw.type] ?? palette.defaultEdge;
  return {
    fill: base,
    rim: mixHex(base, '#ffffff', 0.24),
    pulsePending: false,
    bridgeHalo: false,
  };
}

export function resolveEdgeColor(
  edge: PreparedOntologyEdge,
  lens: OntologyLens,
  palette: OntologyThemePalette,
): string {
  if (lens === 'governance') {
    if (edge.reviewStatus === 'rejected') return palette.reviewRejected;
    if (edge.reviewStatus === 'confirmed') return palette.reviewConfirmed;
    if (edge.reviewRequired || edge.lineStyle === 'dotted') return palette.reviewPending;
    return palette.reviewNeutral;
  }
  if (lens === 'scene' && (edge.raw.type === 'cross_scene_join' || edge.isCrossCluster)) {
    return palette.bridgeAccent;
  }
  if (edge.reviewStatus === 'rejected') return palette.reviewRejected;
  if (edge.lineStyle === 'dotted' || (edge.reviewRequired && edge.reviewStatus !== 'confirmed')) {
    return palette.reviewPending;
  }
  if (edge.lineStyle === 'dashed') return palette.referenceEdge;
  return palette.edgeTypeColors[edge.raw.type] ?? palette.defaultEdge;
}

export function buildFocusSets(focus: SelectedElement | undefined, edges: PreparedOntologyEdge[]) {
  const nodeIds = new Set<string>();
  const edgeIds = new Set<string>();
  if (focus?.kind === 'node') {
    const id = focus.value.id;
    nodeIds.add(id);
    edges.forEach(edge => {
      if (edge.source !== id && edge.target !== id) return;
      edgeIds.add(edge.id);
      nodeIds.add(edge.source);
      nodeIds.add(edge.target);
    });
  } else if (focus?.kind === 'edge') {
    edgeIds.add(focus.value.id);
    nodeIds.add(focus.value.source);
    nodeIds.add(focus.value.target);
  }
  return { nodeIds, edgeIds };
}

export function buildLayerFocusSets(
  graphLayer: OntologyGraphLayerFilter,
  nodes: PreparedOntologyNode[],
  edges: PreparedOntologyEdge[],
) {
  const nodeIds = new Set<string>();
  const edgeIds = new Set<string>();
  if (graphLayer === 'all') return { nodeIds, edgeIds };
  const layerNodes = new Set(nodes.filter(node => node.layer === graphLayer).map(node => node.id));
  layerNodes.forEach(id => nodeIds.add(id));
  edges.forEach(edge => {
    if (!layerNodes.has(edge.source) && !layerNodes.has(edge.target)) return;
    edgeIds.add(edge.id);
    nodeIds.add(edge.source);
    nodeIds.add(edge.target);
  });
  return { nodeIds, edgeIds };
}

/**
 * Initial planar positions:
 * - Real scene clusters form spaced constellations (core entities & scenes at the heart, satellites tightly orbiting their anchor entity!)
 * - Truly isolated global rules form a calm, tidy horizontal ribbon below the main constellations
 */
export function computeInitialClusterPositions(
  nodes: PreparedOntologyNode[],
  clusters: PreparedCluster[],
): Record<string, { x: number; y: number }> {
  const positions: Record<string, { x: number; y: number }> = {};
  const nodeById = new Map(nodes.map(n => [n.id, n]));

  const mainClusters = clusters.filter(c => !c.isIsolatedGroup);
  const isolatedCluster = clusters.find(c => c.isIsolatedGroup);
  const count = Math.max(1, mainClusters.length);
  const orbitRadius = count === 1 ? 0 : count === 2 ? 270 : Math.max(250, 185 + count * 42);

  let lowestMainY = 180;

  mainClusters.forEach((cluster, cIdx) => {
    const angle = count === 2 ? (cIdx === 0 ? Math.PI : 0) : (cIdx / count) * Math.PI * 2 - Math.PI / 2;
    const cx = count === 1 ? 0 : Math.cos(angle) * orbitRadius;
    const cy = count === 1 ? 0 : Math.sin(angle) * orbitRadius * 0.72;

    const members = cluster.nodeIds.map(id => nodeById.get(id)).filter((n): n is PreparedOntologyNode => Boolean(n));

    const coreNodes = members
      .filter(n => !n.isSatellite)
      .sort((a, b) => {
        const sceneBoost = (n: PreparedOntologyNode) => (n.raw.type === 'scene' ? 1 : 0);
        return sceneBoost(b) - sceneBoost(a) || b.degree - a.degree || a.id.localeCompare(b.id);
      });
    const satNodes = members.filter(n => n.isSatellite);

    // Place core nodes (scene + entities + metrics) cleanly around the cluster center
    coreNodes.forEach((node, idx) => {
      if (idx === 0) {
        positions[node.id] = { x: cx, y: cy };
        return;
      }
      const golden = idx * Math.PI * (3 - Math.sqrt(5));
      const r = 64 * Math.sqrt(idx);
      const px = cx + Math.cos(golden) * r;
      const py = cy + Math.sin(golden) * r;
      positions[node.id] = { x: px, y: py };
      lowestMainY = Math.max(lowestMainY, py + 70);
    });

    // Place satellite dimensions/rules in tidy local petals orbiting their anchor entity!
    const satsByAnchor = new Map<string, PreparedOntologyNode[]>();
    satNodes.forEach(sat => {
      const key = sat.anchorId && positions[sat.anchorId] ? sat.anchorId : '__cluster__';
      satsByAnchor.set(key, [...(satsByAnchor.get(key) ?? []), sat]);
    });

    satsByAnchor.forEach((group, anchorKey) => {
      const anchorPos = anchorKey !== '__cluster__' ? positions[anchorKey] : { x: cx, y: cy };
      const baseAngle = Math.atan2(anchorPos.y - cy, anchorPos.x - cx);
      group.forEach((sat, idx) => {
        const ring = Math.floor(idx / 12);
        const idxInRing = idx % 12;
        const countInRing = Math.min(12, group.length - ring * 12);
        const spread = countInRing <= 4 ? Math.PI * 0.9 : Math.PI * 2;
        const startAng = countInRing <= 4 ? baseAngle - spread / 2 : baseAngle;
        const ang = startAng + (idxInRing / Math.max(1, countInRing)) * spread + ring * 0.3;
        const r = 54 + ring * 28;
        const px = anchorPos.x + Math.cos(ang) * r;
        const py = anchorPos.y + Math.sin(ang) * r;
        positions[sat.id] = { x: px, y: py };
        lowestMainY = Math.max(lowestMainY, py + 45);
      });
    });
  });

  // Arrange truly isolated global rules in a clean, calm bottom shelf (never a bloated gray potato!)
  if (isolatedCluster && isolatedCluster.nodeIds.length > 0) {
    const isoNodes = isolatedCluster.nodeIds
      .map(id => nodeById.get(id))
      .filter((n): n is PreparedOntologyNode => Boolean(n))
      .sort((a, b) => a.label.localeCompare(b.label));
    const perRow = Math.min(10, Math.max(5, Math.ceil(Math.sqrt(isoNodes.length * 3.5))));
    const gapX = 46;
    const gapY = 38;
    const startY = lowestMainY + 75;
    isoNodes.forEach((node, idx) => {
      const row = Math.floor(idx / perRow);
      const col = idx % perRow;
      const colsInThisRow = Math.min(perRow, isoNodes.length - row * perRow);
      positions[node.id] = {
        x: (col - (colsInThisRow - 1) / 2) * gapX,
        y: startY + row * gapY,
      };
    });
  }

  return positions;
}

/**
 * Computes clean (x, z) deck coordinates for the 3D layered stack.
 * Uses intra-layer repulsion + cross-layer barycenter alignment so cross-layer arcs stay tidy.
 */
export function computeLayered3DPositions(
  nodes: PreparedOntologyNode[],
  edges: PreparedOntologyEdge[],
): Record<string, { x: number; y: number }> {
  const positions: Record<string, { x: number; y: number }> = {};
  if (!nodes.length) return positions;

  const byLayer: PreparedOntologyNode[][] = [[], [], []];
  nodes.forEach(node => {
    byLayer[node.layerIndex].push(node);
  });

  byLayer.forEach(group => {
    group.sort((a, b) => a.clusterIndex - b.clusterIndex || b.degree - a.degree || a.id.localeCompare(b.id));
    const cols = Math.max(1, Math.ceil(Math.sqrt(group.length * 1.55)));
    const rows = Math.max(1, Math.ceil(group.length / cols));
    const spacingX = group.length > 24 ? 86 : 112;
    const spacingZ = group.length > 24 ? 72 : 90;
    group.forEach((node, idx) => {
      const col = idx % cols;
      const row = Math.floor(idx / cols);
      positions[node.id] = {
        x: (col - (cols - 1) / 2) * spacingX,
        y: (row - (rows - 1) / 2) * spacingZ,
      };
    });
  });

  const intraNeighbors = new Map<string, string[]>();
  const crossNeighbors = new Map<string, string[]>();
  const layerOf = new Map(nodes.map(n => [n.id, n.layerIndex]));
  edges.forEach(edge => {
    if (edge.source === edge.target) return;
    const lA = layerOf.get(edge.source);
    const lB = layerOf.get(edge.target);
    if (lA === undefined || lB === undefined) return;
    const targetMap = lA === lB ? intraNeighbors : crossNeighbors;
    targetMap.set(edge.source, [...(targetMap.get(edge.source) ?? []), edge.target]);
    targetMap.set(edge.target, [...(targetMap.get(edge.target) ?? []), edge.source]);
  });

  for (let iter = 0; iter < 90; iter += 1) {
    const step = Math.max(0.18, 1 - iter / 90);
    byLayer.forEach(group => {
      if (group.length <= 1) return;
      const forces = new Map<string, { x: number; y: number }>();
      group.forEach(n => forces.set(n.id, { x: 0, y: 0 }));

      for (let i = 0; i < group.length; i += 1) {
        const a = group[i];
        const pa = positions[a.id];
        for (let j = i + 1; j < group.length; j += 1) {
          const b = group[j];
          const pb = positions[b.id];
          const dx = pa.x - pb.x || 0.1;
          const dy = pa.y - pb.y || 0.1;
          const dist = Math.max(20, Math.hypot(dx, dy));
          const minSep = a.isSatellite && b.isSatellite ? 66 : 94;
          if (dist < minSep * 2.4) {
            const rep = ((minSep * minSep) / (dist * dist)) * 1.1;
            const fx = (dx / dist) * rep;
            const fy = (dy / dist) * rep;
            forces.get(a.id)!.x += fx;
            forces.get(a.id)!.y += fy;
            forces.get(b.id)!.x -= fx;
            forces.get(b.id)!.y -= fy;
          }
        }
      }

      group.forEach(node => {
        const p = positions[node.id];
        const f = forces.get(node.id)!;

        (intraNeighbors.get(node.id) ?? []).forEach(otherId => {
          const op = positions[otherId];
          if (!op) return;
          const dx = op.x - p.x;
          const dy = op.y - p.y;
          const dist = Math.max(1, Math.hypot(dx, dy));
          const pull = (dist - 108) * 0.024;
          f.x += (dx / dist) * pull;
          f.y += (dy / dist) * pull;
        });

        const cross = crossNeighbors.get(node.id) ?? [];
        if (cross.length) {
          let avgX = 0;
          let avgY = 0;
          cross.forEach(otherId => {
            const op = positions[otherId];
            if (op) {
              avgX += op.x;
              avgY += op.y;
            }
          });
          avgX /= cross.length;
          avgY /= cross.length;
          f.x += (avgX - p.x) * 0.05;
          f.y += (avgY - p.y) * 0.05;
        }

        f.x -= p.x * 0.014;
        f.y -= p.y * 0.016;
      });

      group.forEach(node => {
        const f = forces.get(node.id)!;
        const p = positions[node.id];
        p.x += Math.max(-18, Math.min(18, f.x)) * step;
        p.y += Math.max(-18, Math.min(18, f.y)) * step;
      });
    });
  }

  return positions;
}

export type RadialEgoRing = {
  radius: number;
  label: string;
  count: number;
};

export type RadialEgoResult = {
  positions: Record<string, { x: number; y: number }>;
  rings: RadialEgoRing[];
};

export function computeRadialEgoLayout(
  centerId: string,
  nodes: PreparedOntologyNode[],
  edges: PreparedOntologyEdge[],
): RadialEgoResult {
  const positions: Record<string, { x: number; y: number }> = {};
  const rings: RadialEgoRing[] = [];
  const center = nodes.find(n => n.id === centerId);
  if (!center) return { positions, rings };

  positions[center.id] = { x: 0, y: 0 };
  const others = nodes.filter(n => n.id !== centerId);

  const ring1Nodes = others
    .filter(n => n.raw.type === 'entity' || n.raw.type === 'metric')
    .sort((a, b) => a.clusterIndex - b.clusterIndex || b.degree - a.degree || a.label.localeCompare(b.label));

  const ring2Nodes = others
    .filter(n => n.raw.type !== 'entity' && n.raw.type !== 'metric')
    .sort((a, b) => a.layerIndex - b.layerIndex || a.clusterIndex - b.clusterIndex || a.label.localeCompare(b.label));

  const angleOf = new Map<string, number>();

  const ring1Radius = ring1Nodes.length ? Math.max(140, Math.min(310, 115 + ring1Nodes.length * 13)) : 0;
  if (ring1Nodes.length) {
    ring1Nodes.forEach((node, idx) => {
      const angle = (idx / ring1Nodes.length) * Math.PI * 2 - Math.PI / 2;
      angleOf.set(node.id, angle);
      positions[node.id] = {
        x: Math.cos(angle) * ring1Radius,
        y: Math.sin(angle) * ring1Radius,
      };
    });
    rings.push({ radius: ring1Radius, label: '核心语义 · 实体与指标', count: ring1Nodes.length });
  }

  if (ring2Nodes.length) {
    const neighborAngles = new Map<string, number[]>();
    edges.forEach(edge => {
      if (angleOf.has(edge.source) && !angleOf.has(edge.target)) {
        neighborAngles.set(edge.target, [...(neighborAngles.get(edge.target) ?? []), angleOf.get(edge.source)!]);
      } else if (angleOf.has(edge.target) && !angleOf.has(edge.source)) {
        neighborAngles.set(edge.source, [...(neighborAngles.get(edge.source) ?? []), angleOf.get(edge.target)!]);
      }
    });
    ring2Nodes.sort((a, b) => {
      const aList = neighborAngles.get(a.id);
      const bList = neighborAngles.get(b.id);
      const aAng = aList?.length ? aList.reduce((s, v) => s + v, 0) / aList.length : 99;
      const bAng = bList?.length ? bList.reduce((s, v) => s + v, 0) / bList.length : 99;
      return aAng - bAng || a.layerIndex - b.layerIndex || a.label.localeCompare(b.label);
    });

    const baseR = ring1Nodes.length ? ring1Radius + 125 : 155;
    const ring2Radius = Math.max(baseR, Math.min(500, baseR + ring2Nodes.length * 9));
    ring2Nodes.forEach((node, idx) => {
      const angle = (idx / ring2Nodes.length) * Math.PI * 2 - Math.PI / 2 + (ring1Nodes.length ? 0.14 : 0);
      positions[node.id] = {
        x: Math.cos(angle) * ring2Radius,
        y: Math.sin(angle) * ring2Radius,
      };
    });
    rings.push({ radius: ring2Radius, label: '分析规则与场景映射', count: ring2Nodes.length });
  }

  return { positions, rings };
}
