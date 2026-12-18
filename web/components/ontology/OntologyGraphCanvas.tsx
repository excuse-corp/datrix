import type {
  OntologyGraph,
  OntologyNeighborhoodResponse,
  OntologyNode,
  OntologyReviewItem,
  OntologyReviewState,
} from '@/utils/ontology';
import {
  AimOutlined,
  BranchesOutlined,
  CheckCircleFilled,
  CloseCircleFilled,
  CloseOutlined,
  CompressOutlined,
  FilterOutlined,
  FullscreenOutlined,
  LoadingOutlined,
  ReloadOutlined,
  RollbackOutlined,
  SaveOutlined,
  SearchOutlined,
} from '@ant-design/icons';
import { Button, Checkbox, Descriptions, Empty, Input, Segmented, Select, Space, Tag, Tooltip, message } from 'antd';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import OntologyFlatGravityCanvas from './OntologyFlatGravityCanvas';
import styles from './OntologyGraphCanvas.module.css';
import OntologyReviewDetails from './OntologyReviewDetails';
import OntologySpatial3DCanvas from './OntologySpatial3DCanvas';
import {
  ALL_NODE_TYPES,
  EDGE_LABEL,
  FLAT_LAYOUT_KEY,
  LAYERED_LAYOUT_KEY,
  LAYERS,
  TYPE_LABEL,
  edgeOrigin,
  nodeLayer,
  nodeSearchHaystack,
  nodeSourceLabel,
  prepareOntologyGraphData,
  resolveClusterColor,
  textValue,
  useOntologyThemePalette,
  type OntologyEngineHandle,
  type OntologyGraphLayerFilter,
  type OntologyLens,
  type SelectedElement,
} from './ontologyGraphModel';

const EMPTY_LAYOUT: Record<string, unknown> = {};

const NODE_SHAPE_CLASS: Record<OntologyNode['type'], string> = {
  entity: styles.entityShape,
  metric: styles.metricShape,
  scene: styles.sceneShape,
  rule: styles.ruleShape,
  analysis_dimension: styles.dimensionShape,
  analysis_path: styles.pathShape,
  analysis_rule: styles.analysisRuleShape,
};

function stringifyData(value: unknown) {
  if (!value || typeof value !== 'object' || !Object.keys(value as Record<string, unknown>).length) return '无';
  return JSON.stringify(value, null, 2);
}

type OntologyGraphCanvasProps = {
  graph?: OntologyGraph;
  graphLayer: OntologyGraphLayerFilter;
  onGraphLayerChange: (layer: OntologyGraphLayerFilter) => void;
  layout?: Record<string, unknown>;
  onSaveLayout?: (layout: Record<string, unknown>) => Promise<void> | void;
  reviewState?: OntologyReviewState;
  onReviewObject?: (
    item: OntologyReviewItem,
    decision: 'confirmed' | 'rejected' | 'candidate',
    comment: string,
  ) => Promise<void> | void;
  focusTarget?: Pick<OntologyReviewItem, 'target_type' | 'target_id'>;
  onFocusTargetHandled?: () => void;
  graphRevision?: number;
  hasUnsavedGraph?: boolean;
  onLoadNeighborhood?: (nodeId: string) => Promise<OntologyNeighborhoodResponse>;
  embedded?: boolean;
  compact?: boolean;
};

export default function OntologyGraphCanvas({
  graph,
  graphLayer,
  onGraphLayerChange,
  layout = EMPTY_LAYOUT,
  onSaveLayout,
  reviewState,
  onReviewObject,
  focusTarget,
  onFocusTargetHandled,
  graphRevision,
  hasUnsavedGraph = false,
  onLoadNeighborhood,
  embedded = false,
  compact = false,
}: OntologyGraphCanvasProps) {
  const containerRef = useRef<HTMLDivElement>(null);
  const engineRef = useRef<OntologyEngineHandle>(null);
  const palette = useOntologyThemePalette();

  const [types, setTypes] = useState<OntologyNode['type'][]>(ALL_NODE_TYPES);
  const [scene, setScene] = useState<string>();
  const [search, setSearch] = useState('');
  const [selected, setSelected] = useState<SelectedElement>();
  const [hovered, setHovered] = useState<SelectedElement>();
  const [filtersOpen, setFiltersOpen] = useState(!compact);
  const [neighborhoodResponse, setNeighborhoodResponse] = useState<OntologyNeighborhoodResponse>();
  const [neighborhoodLoading, setNeighborhoodLoading] = useState(false);
  const neighborhoodRequestId = useRef(0);
  const [focusPinIds, setFocusPinIds] = useState<string[]>([]);
  const [focusPinEdgeId, setFocusPinEdgeId] = useState<string>();
  const [fullscreen, setFullscreen] = useState(false);
  const [saving, setSaving] = useState(false);
  const [layoutDirty, setLayoutDirty] = useState(false);
  const [spatial, setSpatial] = useState(true);
  const [lens, setLens] = useState<OntologyLens>('structure');
  const [showRuleCandidates, setShowRuleCandidates] = useState(true);
  const [neighborhoodOnly, setNeighborhoodOnly] = useState(false);
  const [neighborhoodCenter, setNeighborhoodCenter] = useState<string>();
  const [searchTarget, setSearchTarget] = useState<string>();
  const [reviewComment, setReviewComment] = useState('');

  const workingPositions = useRef<Record<string, Record<string, { x: number; y: number }>>>({});
  const layoutKey = spatial ? LAYERED_LAYOUT_KEY : FLAT_LAYOUT_KEY;

  useEffect(() => {
    setFiltersOpen(!compact);
  }, [compact]);

  useEffect(() => {
    neighborhoodRequestId.current += 1;
    setNeighborhoodResponse(undefined);
    setNeighborhoodLoading(false);
    setNeighborhoodOnly(false);
    setNeighborhoodCenter(undefined);
    setSelected(undefined);
    setFocusPinIds([]);
    setFocusPinEdgeId(undefined);
    workingPositions.current = {};
    setLayoutDirty(false);
  }, [graphRevision]);

  useEffect(() => {
    if (!hasUnsavedGraph) return;
    neighborhoodRequestId.current += 1;
    setNeighborhoodResponse(undefined);
    setNeighborhoodLoading(false);
    setNeighborhoodOnly(false);
  }, [hasUnsavedGraph]);

  const sceneOptions = useMemo(
    () =>
      (graph?.nodes ?? []).filter(node => node.type === 'scene').map(node => ({ value: node.id, label: node.name })),
    [graph],
  );

  const reviewItems = useMemo(() => reviewState?.items ?? [], [reviewState?.items]);
  const neighborhoodFocusNodeId = neighborhoodOnly ? neighborhoodCenter : undefined;

  const viewGraph = useMemo(() => {
    if (!graph) return undefined;
    if (!neighborhoodResponse || neighborhoodResponse.center_node_id !== neighborhoodFocusNodeId) {
      return graph;
    }
    const allowedNodeIds = new Set((graph?.nodes ?? []).map(node => node.id));
    const nodes = neighborhoodResponse.graph.nodes.filter(node => allowedNodeIds.has(node.id));
    const includedIds = new Set(nodes.map(node => node.id));
    const returnedEdgeIds = new Set(neighborhoodResponse.graph.edges.map(edge => edge.id));
    const edges = graph.edges.filter(
      edge => returnedEdgeIds.has(edge.id) && includedIds.has(edge.source) && includedIds.has(edge.target),
    );
    return { nodes, edges };
  }, [graph, neighborhoodFocusNodeId, neighborhoodResponse]);

  const pinnedNodeIds = useMemo(() => {
    const ids = new Set<string>();
    focusPinIds.forEach(id => ids.add(id));
    if (focusTarget?.target_type === 'node') ids.add(focusTarget.target_id);
    if (focusTarget?.target_type === 'edge') {
      const edge = (viewGraph?.edges ?? []).find(item => item.id === focusTarget.target_id);
      if (edge) {
        ids.add(edge.source);
        ids.add(edge.target);
      }
    }
    return [...ids];
  }, [focusPinIds, focusTarget, viewGraph]);

  const pinnedEdgeId = focusTarget?.target_type === 'edge' ? focusTarget.target_id : focusPinEdgeId;

  const graphPayload = useMemo(() => {
    const activeLayout: Record<string, unknown> = {
      ...(!spatial && !(FLAT_LAYOUT_KEY in layout) ? layout : {}),
      ...(layout[layoutKey] as Record<string, unknown> | undefined),
      ...workingPositions.current[layoutKey],
    };

    const payload = prepareOntologyGraphData({
      graph: viewGraph && {
        nodes: viewGraph.nodes,
        edges: viewGraph.edges.filter(
          edge =>
            edge.type !== 'rule_reference' ||
            edge.data?.review_status === 'confirmed' ||
            showRuleCandidates ||
            (focusTarget?.target_type === 'edge' && edge.id === focusTarget.target_id),
        ),
      },
      layout: activeLayout,
      types,
      scene,
      reviewItems,
      focusNodeId: neighborhoodFocusNodeId,
      neighborhoodOnly,
      searchQuery: '',
      pinnedNodeIds,
      pinnedEdgeId,
    });

    return neighborhoodResponse
      ? {
          ...payload,
          totalNodeCount: neighborhoodResponse.total_node_count,
          totalEdgeCount: neighborhoodResponse.total_edge_count,
        }
      : { ...payload, totalNodeCount: graph?.nodes.length ?? 0, totalEdgeCount: graph?.edges.length ?? 0 };
  }, [
    focusTarget,
    graph,
    layout,
    layoutKey,
    neighborhoodFocusNodeId,
    neighborhoodOnly,
    neighborhoodResponse,
    pinnedEdgeId,
    pinnedNodeIds,
    reviewItems,
    scene,
    showRuleCandidates,
    spatial,
    types,
    viewGraph,
  ]);

  const searchResults = useMemo(() => {
    const query = search.trim().toLowerCase();
    return query ? (graph?.nodes ?? []).filter(node => nodeSearchHaystack(node).includes(query)) : [];
  }, [graph, search]);

  useEffect(() => {
    if (!selected) return;
    const visible = selected.kind === 'node' ? graphPayload.visibleNodeIds : graphPayload.visibleEdgeIds;
    if (!visible.has(selected.value.id)) setSelected(undefined);
  }, [graphPayload.visibleEdgeIds, graphPayload.visibleNodeIds, selected]);

  useEffect(() => {
    setReviewComment('');
  }, [selected?.kind, selected?.value.id]);

  // Handle focusTarget jumped from Governance / Review Panel
  useEffect(() => {
    if (!focusTarget) return;
    if (neighborhoodOnly) {
      neighborhoodRequestId.current += 1;
      setNeighborhoodResponse(undefined);
      setNeighborhoodLoading(false);
      setNeighborhoodOnly(false);
      setNeighborhoodCenter(undefined);
      return;
    }
    if (scene || types.length !== ALL_NODE_TYPES.length) {
      setTypes(ALL_NODE_TYPES);
      setScene(undefined);
      return;
    }
    const frame = window.requestAnimationFrame(() => {
      let found = false;
      if (focusTarget.target_type === 'node') {
        const target = graphPayload.visibleRawNodes.find(node => node.id === focusTarget.target_id);
        if (target) {
          found = true;
          setFocusPinIds([target.id]);
          setFocusPinEdgeId(undefined);
          setSelected({ kind: 'node', value: target });
          engineRef.current?.focusNode(target.id);
        }
      } else {
        const target = graphPayload.visibleRawEdges.find(edge => edge.id === focusTarget.target_id);
        if (target) {
          found = true;
          setFocusPinIds([target.source, target.target]);
          setFocusPinEdgeId(target.id);
          if (target.type === 'rule_reference') setShowRuleCandidates(true);
          setSelected({ kind: 'edge', value: target });
          engineRef.current?.focusEdge(target.id);
        }
      }
      if (found) onFocusTargetHandled?.();
    });
    return () => window.cancelAnimationFrame(frame);
  }, [
    focusTarget,
    graphPayload.visibleRawEdges,
    graphPayload.visibleRawNodes,
    neighborhoodOnly,
    onFocusTargetHandled,
    scene,
    types.length,
  ]);

  useEffect(() => {
    const onFullscreenChange = () => {
      setFullscreen(Boolean(document.fullscreenElement));
      window.setTimeout(() => engineRef.current?.fitView(), 120);
    };
    document.addEventListener('fullscreenchange', onFullscreenChange);
    return () => document.removeEventListener('fullscreenchange', onFullscreenChange);
  }, []);

  const fitView = useCallback(() => {
    engineRef.current?.fitView();
  }, []);

  const loadNeighborhood = useCallback(
    async (node: OntologyNode) => {
      neighborhoodRequestId.current += 1;
      setNeighborhoodResponse(undefined);
      setNeighborhoodLoading(false);
      setNeighborhoodCenter(node.id);
      setSelected({ kind: 'node', value: node });
      setNeighborhoodOnly(true);
      if (!onLoadNeighborhood || hasUnsavedGraph) {
        setNeighborhoodResponse(undefined);
        return;
      }

      const requestId = neighborhoodRequestId.current + 1;
      neighborhoodRequestId.current = requestId;
      setNeighborhoodLoading(true);
      try {
        const response = await onLoadNeighborhood(node.id);
        if (neighborhoodRequestId.current === requestId) setNeighborhoodResponse(response);
      } catch (error) {
        if (neighborhoodRequestId.current === requestId) {
          setNeighborhoodResponse(undefined);
          message.error(error instanceof Error ? error.message : '加载节点邻域失败');
        }
      } finally {
        if (neighborhoodRequestId.current === requestId) setNeighborhoodLoading(false);
      }
    },
    [hasUnsavedGraph, onLoadNeighborhood],
  );

  const showFullGraph = useCallback(() => {
    neighborhoodRequestId.current += 1;
    setNeighborhoodResponse(undefined);
    setNeighborhoodLoading(false);
    setNeighborhoodOnly(false);
    setNeighborhoodCenter(undefined);
  }, []);

  const toggleNeighborhood = useCallback(() => {
    if (neighborhoodOnly) {
      showFullGraph();
      return;
    }
    if (selected?.kind === 'node') void loadNeighborhood(selected.value);
  }, [loadNeighborhood, neighborhoodOnly, selected, showFullGraph]);

  const handlePositionsDirty = useCallback(
    (positions: Record<string, { x: number; y: number }>) => {
      workingPositions.current[layoutKey] = {
        ...workingPositions.current[layoutKey],
        ...positions,
      };
      setLayoutDirty(true);
    },
    [layoutKey],
  );

  const runAutoLayout = useCallback(() => {
    delete workingPositions.current[layoutKey];
    engineRef.current?.resetAutoLayout();
    setLayoutDirty(true);
  }, [layoutKey]);

  const saveLayout = async () => {
    if (!onSaveLayout) return;
    setSaving(true);
    try {
      const currentPositions = engineRef.current?.getPositions() ?? {};
      const saved: Record<string, unknown> = { ...layout };
      const activePositions = {
        ...(!spatial && !(FLAT_LAYOUT_KEY in layout) ? layout : {}),
        ...(layout[layoutKey] as Record<string, unknown> | undefined),
        ...workingPositions.current[layoutKey],
        ...currentPositions,
      };
      Object.assign(saved, workingPositions.current, { [layoutKey]: activePositions });
      await onSaveLayout(saved);
      workingPositions.current = {};
      setLayoutDirty(false);
    } finally {
      setSaving(false);
    }
  };

  const toggleFullscreen = async () => {
    try {
      if (document.fullscreenElement) await document.exitFullscreen();
      else await containerRef.current?.requestFullscreen();
    } finally {
      setFullscreen(Boolean(document.fullscreenElement));
    }
  };

  const locateSearchResult = (node: OntologyNode) => {
    showFullGraph();
    onGraphLayerChange('all');
    setScene(undefined);
    setTypes(ALL_NODE_TYPES);
    setFocusPinIds([node.id]);
    setFocusPinEdgeId(undefined);
    setSearchTarget(node.id);
    setSearch('');
  };

  useEffect(() => {
    if (!searchTarget) return;
    const target = graphPayload.visibleRawNodes.find(node => node.id === searchTarget);
    if (!target) return;
    const frame = window.requestAnimationFrame(() => {
      setSelected({ kind: 'node', value: target });
      engineRef.current?.focusNode(target.id);
      setSearchTarget(undefined);
    });
    return () => window.cancelAnimationFrame(frame);
  }, [graphPayload.visibleRawNodes, searchTarget]);

  const locateFirstSearchMatch = () => {
    if (searchResults[0]) locateSearchResult(searchResults[0]);
  };

  const selectedType = selected?.value.type;
  const selectedTagColor =
    selected?.kind === 'node'
      ? palette.nodeTypeColors[selected.value.type]
      : selected?.kind === 'edge'
        ? (palette.edgeTypeColors[selected.value.type] ?? palette.defaultEdge)
        : undefined;
  const selectedTagLabel =
    selected?.kind === 'node'
      ? TYPE_LABEL[selected.value.type]
      : selected?.kind === 'edge'
        ? EDGE_LABEL[selected.value.type] || selected.value.type
        : '';

  const empty = !graphPayload.visibleNodeCount;
  const selectedReview = selected
    ? reviewItems.find(item => item.target_type === selected.kind && item.target_id === selected.value.id)
    : undefined;
  const selectedReviewEvents = selected
    ? (reviewState?.events ?? [])
        .filter(
          event =>
            event.event_type === 'object_review' &&
            event.target_type === selected.kind &&
            event.target_id === selected.value.id,
        )
        .slice(-5)
        .reverse()
    : [];

  const layerOptions = [{ value: 'all', label: '全部层' } as const, ...LAYERS];
  const hasActiveFilters =
    graphLayer !== 'all' || Boolean(scene) || types.length < ALL_NODE_TYPES.length || !showRuleCandidates;
  const selectedRelations =
    selected?.kind === 'node'
      ? graphPayload.visibleRawEdges.filter(
          edge => edge.source === selected.value.id || edge.target === selected.value.id,
        )
      : [];
  const nodeById = useMemo(() => new Map((graph?.nodes ?? []).map(node => [node.id, node])), [graph]);
  const egoCenterNode = neighborhoodOnly && neighborhoodCenter ? nodeById.get(neighborhoodCenter) : undefined;

  return (
    <div ref={containerRef} className={`${styles.workbench} ${embedded ? styles.embedded : ''}`}>
      <div className={styles.workbenchToolbar}>
        <div className={styles.toolbarLeft}>
          <button
            type='button'
            className={styles.filterToggleBtn}
            aria-expanded={filtersOpen}
            onClick={() => setFiltersOpen(current => !current)}
          >
            <FilterOutlined />
            <span>筛选</span>
            {hasActiveFilters && <span className={styles.filterActiveDot} />}
          </button>

          <Segmented<'spatial' | 'flat'>
            size='small'
            value={spatial ? 'spatial' : 'flat'}
            onChange={value => {
              setHovered(undefined);
              setSpatial(value === 'spatial');
            }}
            options={[
              { value: 'spatial', label: '3D 分层' },
              { value: 'flat', label: '重力平面' },
            ]}
          />

          <Segmented<OntologyLens>
            size='small'
            value={lens}
            onChange={value => setLens(value)}
            options={[
              { value: 'structure', label: '结构透镜' },
              { value: 'governance', label: '治理透镜' },
              { value: 'scene', label: '场景透镜' },
            ]}
          />

          <Segmented
            size='small'
            value={neighborhoodOnly ? 'neighborhood' : 'overview'}
            onChange={value => {
              if (value === 'overview') showFullGraph();
              else if (selected?.kind === 'node') void loadNeighborhood(selected.value);
            }}
            options={[
              { value: 'overview', label: '全景' },
              { value: 'neighborhood', label: '径向星环', disabled: selected?.kind !== 'node' && !neighborhoodOnly },
            ]}
          />
        </div>

        <div className={styles.toolbarRight}>
          <Select
            showSearch
            allowClear
            size='small'
            aria-label='搜索本体节点'
            className={styles.search}
            placeholder='搜索节点名称、别名或标识'
            searchValue={search}
            value={undefined}
            filterOption={false}
            onSearch={setSearch}
            onClear={() => setSearch('')}
            onSelect={value => {
              const node = graph?.nodes.find(item => item.id === value);
              if (node) locateSearchResult(node);
            }}
            options={searchResults.map(node => ({
              value: node.id,
              label: `${node.name || node.id} · ${TYPE_LABEL[node.type]}`,
            }))}
            notFoundContent={search ? '没有匹配的节点' : '输入名称、别名或标识'}
          />
          <div className={styles.canvasActions}>
            {searchResults.length > 0 && (
              <Tooltip title='定位首个匹配结果'>
                <button type='button' className={styles.canvasActionBtn} onClick={locateFirstSearchMatch}>
                  <SearchOutlined />
                </button>
              </Tooltip>
            )}
            <Tooltip title='适应画布'>
              <button type='button' className={styles.canvasActionBtn} onClick={fitView}>
                <AimOutlined />
              </button>
            </Tooltip>
            <Tooltip title={neighborhoodOnly ? '返回全景视图' : '以选中节点为中心展开一跳径向星环'}>
              <button
                type='button'
                className={`${styles.canvasActionBtn} ${neighborhoodOnly ? styles.canvasActionBtnActive : ''}`}
                disabled={(selected?.kind !== 'node' && !neighborhoodOnly) || neighborhoodLoading}
                onClick={toggleNeighborhood}
              >
                {neighborhoodLoading ? <LoadingOutlined /> : <BranchesOutlined />}
              </button>
            </Tooltip>
            <Tooltip title='重新自动布局'>
              <button type='button' className={styles.canvasActionBtn} onClick={runAutoLayout}>
                <ReloadOutlined />
              </button>
            </Tooltip>
            <Tooltip title={layoutDirty ? '保存当前节点布局（有未保存位置更改）' : '保存节点布局'}>
              <button
                type='button'
                className={styles.canvasActionBtn}
                disabled={saving}
                onClick={() => void saveLayout()}
              >
                {saving ? <LoadingOutlined /> : <SaveOutlined />}
                {layoutDirty && <span className={styles.dirtyDot} />}
              </button>
            </Tooltip>
            <Tooltip title={fullscreen ? '退出全屏' : '全屏查看图谱'}>
              <button type='button' className={styles.canvasActionBtn} onClick={() => void toggleFullscreen()}>
                {fullscreen ? <CompressOutlined /> : <FullscreenOutlined />}
              </button>
            </Tooltip>
          </div>
        </div>
      </div>

      <div
        className={styles.workbenchBody}
        data-filters={filtersOpen ? 'open' : 'closed'}
        data-detail={selected ? 'open' : 'closed'}
      >
        {filtersOpen && (
          <aside className={styles.filters} aria-label='筛选图谱'>
            <div className={styles.filterHeader}>
              <strong>图谱筛选</strong>
              {hasActiveFilters && (
                <button
                  type='button'
                  className={styles.resetLink}
                  onClick={() => {
                    setTypes(ALL_NODE_TYPES);
                    setScene(undefined);
                    setShowRuleCandidates(true);
                    showFullGraph();
                    onGraphLayerChange('all');
                  }}
                >
                  重置
                </button>
              )}
            </div>
            <div className={styles.filterTitle}>本体三层</div>
            {layerOptions.map(option => (
              <button
                key={option.value}
                type='button'
                className={styles.layerButton}
                aria-pressed={graphLayer === option.value}
                onClick={() => {
                  setSelected(undefined);
                  setHovered(undefined);
                  onGraphLayerChange(option.value);
                }}
              >
                <span className={styles.layerName}>
                  {option.value !== 'all' && <i className={styles.layerDot} data-layer={option.value} />}
                  {option.label}
                </span>
                <span className={styles.layerCount}>
                  {option.value === 'all'
                    ? (graph?.nodes.length ?? 0)
                    : (graph?.nodes ?? []).filter(node => nodeLayer(node.type) === option.value).length}
                </span>
              </button>
            ))}
            <div className={styles.filterDivider} />
            <div className={styles.filterTitle}>节点类型</div>
            {ALL_NODE_TYPES.map(type => (
              <label key={type} className={styles.typeFilter}>
                <Checkbox
                  checked={types.includes(type)}
                  onChange={event =>
                    setTypes(current =>
                      event.target.checked ? [...current, type] : current.filter(item => item !== type),
                    )
                  }
                />
                <span
                  className={`${styles.typeSwatch} ${NODE_SHAPE_CLASS[type]}`}
                  style={{ background: palette.nodeTypeColors[type] }}
                />
                <span>{TYPE_LABEL[type]}</span>
                <span className={styles.filterCount}>
                  {(graph?.nodes ?? []).filter(node => node.type === type).length}
                </span>
              </label>
            ))}
            <div className={styles.filterDivider} />
            <Checkbox checked={showRuleCandidates} onChange={event => setShowRuleCandidates(event.target.checked)}>
              显示规则候选连线
            </Checkbox>
            <div className={styles.filterDivider} />
            <div className={styles.filterTitle}>来源场景</div>
            <Select
              allowClear
              showSearch
              size='small'
              optionFilterProp='label'
              aria-label='来源场景'
              placeholder='全部场景'
              className='w-full'
              options={sceneOptions}
              value={scene}
              onChange={setScene}
            />

            {lens === 'scene' && graphPayload.clusters.length > 0 && (
              <>
                <div className={styles.filterDivider} />
                <div className={styles.filterTitle}>场景群落图例</div>
                <div className={styles.sceneLegendList}>
                  {graphPayload.clusters.slice(0, 8).map(cluster => (
                    <button
                      key={cluster.id}
                      type='button'
                      className={styles.sceneLegendRow}
                      onClick={() => !cluster.isManual && setScene(scene === cluster.id ? undefined : cluster.id)}
                      disabled={cluster.isManual}
                    >
                      <i style={{ background: resolveClusterColor(cluster.index, cluster.isManual, palette) }} />
                      <span className='truncate'>{cluster.label}</span>
                      <b>{cluster.nodeIds.length}</b>
                    </button>
                  ))}
                </div>
              </>
            )}
          </aside>
        )}

        <div
          className={`${styles.canvas} ${spatial ? styles.spatial : styles.flat}`}
          data-view={spatial ? 'spatial' : 'flat'}
        >
          {spatial ? (
            <OntologySpatial3DCanvas
              ref={engineRef}
              data={graphPayload}
              palette={palette}
              lens={lens}
              graphLayer={graphLayer}
              onGraphLayerChange={onGraphLayerChange}
              searchQuery={search}
              selected={selected}
              hovered={hovered}
              neighborhoodOnly={neighborhoodOnly}
              neighborhoodCenter={neighborhoodCenter}
              onSelect={setSelected}
              onHover={setHovered}
              onNodeDoubleClick={node => void loadNeighborhood(node)}
              onPositionsDirty={handlePositionsDirty}
            />
          ) : (
            <OntologyFlatGravityCanvas
              ref={engineRef}
              data={graphPayload}
              palette={palette}
              lens={lens}
              graphLayer={graphLayer}
              searchQuery={search}
              selected={selected}
              hovered={hovered}
              neighborhoodOnly={neighborhoodOnly}
              neighborhoodCenter={neighborhoodCenter}
              onSelect={setSelected}
              onHover={setHovered}
              onNodeDoubleClick={node => void loadNeighborhood(node)}
              onPositionsDirty={handlePositionsDirty}
            />
          )}

          {/* Radial Ego Focus Active Banner (Enhancement #1) */}
          {neighborhoodOnly && egoCenterNode && (
            <div className={styles.radialBanner}>
              <span className={styles.radialBannerDot} />
              <span>
                径向星环聚焦：<strong>{egoCenterNode.name || egoCenterNode.id}</strong>（{graphPayload.visibleNodeCount}{' '}
                节点）
              </span>
              <button type='button' className={styles.radialBannerBack} onClick={showFullGraph}>
                <RollbackOutlined />
                <span>返回全景</span>
              </button>
            </div>
          )}

          {/* Top-Right Dynamic Lens Legend */}
          <div className={styles.lensLegend}>
            {lens === 'structure' && (
              <>
                <span>
                  <i className={styles.legendLine} style={{ borderColor: palette.defaultEdge }} />
                  显式关系
                </span>
                <span>
                  <i className={styles.legendLineDashed} style={{ borderColor: palette.referenceEdge }} />
                  属性 / 规则引用
                </span>
                <span>
                  <i className={styles.legendLineDotted} style={{ borderColor: palette.reviewPending }} />
                  规则候选
                </span>
              </>
            )}
            {lens === 'governance' && (
              <>
                <span>
                  <i className={styles.legendDot} style={{ background: palette.reviewConfirmed }} />
                  已确认
                </span>
                <span>
                  <i className={styles.legendDotPulse} style={{ background: palette.reviewPending }} />
                  待必审
                </span>
                <span>
                  <i className={styles.legendDot} style={{ background: palette.reviewRejected }} />
                  已驳回
                </span>
                <span>
                  <i className={styles.legendDot} style={{ background: palette.reviewNeutral }} />
                  未审阅
                </span>
              </>
            )}
            {lens === 'scene' && (
              <>
                <span>
                  <i className={styles.legendBridgeRing} style={{ borderColor: palette.bridgeAccent }} />
                  跨场景枢纽节点
                </span>
                <span>
                  <i className={styles.legendLine} style={{ borderColor: palette.bridgeAccent }} />
                  跨场景桥接连线
                </span>
              </>
            )}
          </div>

          {empty && (
            <div className='pointer-events-none absolute inset-0 z-10 flex items-center justify-center'>
              <Empty description='没有与当前筛选条件匹配的本体节点' />
            </div>
          )}
        </div>

        {selected && (
          <aside className={styles.detailPanel} aria-label='对象详情'>
            <div className={styles.detailHeader}>
              <div className='flex min-w-0 items-center gap-2'>
                {selectedType && <Tag color={selectedTagColor}>{selectedTagLabel}</Tag>}
                <strong className='truncate text-sm'>{selected.value.name}</strong>
              </div>
              <Button
                type='text'
                size='small'
                aria-label='关闭对象详情'
                icon={<CloseOutlined />}
                onClick={() => setSelected(undefined)}
              />
            </div>

            <div className={styles.detailBody}>
              {selected.kind === 'node' && (
                <>
                  <p className={styles.nodeDescription}>{selected.value.description || '暂无定义'}</p>
                  <Button
                    block
                    size='small'
                    onClick={() => void loadNeighborhood(selected.value)}
                    loading={neighborhoodLoading}
                    disabled={neighborhoodOnly && neighborhoodCenter === selected.value.id}
                  >
                    {neighborhoodOnly && neighborhoodCenter === selected.value.id
                      ? '当前正在径向星环聚焦'
                      : '展开一跳径向星环'}
                  </Button>
                  <div className={styles.relationHeading}>
                    关联关系 <span>{selectedRelations.length}</span>
                  </div>
                  <div className={styles.relationList}>
                    {['显式关系', '属性引用', '规则引用'].map(origin => {
                      const relations = selectedRelations.filter(edge => edgeOrigin(edge) === origin);
                      if (!relations.length) return null;
                      return (
                        <div key={origin}>
                          <div className={styles.relationOrigin}>{origin}</div>
                          {relations.map(edge => {
                            const outgoing = edge.source === selected.value.id;
                            const otherId = outgoing ? edge.target : edge.source;
                            const other = nodeById.get(otherId);
                            return (
                              <div key={edge.id} className={styles.relationRow}>
                                <button
                                  type='button'
                                  onClick={() => {
                                    if (other) {
                                      setSelected({ kind: 'node', value: other });
                                      engineRef.current?.focusNode(other.id);
                                    }
                                  }}
                                  disabled={!other}
                                >
                                  {other?.name || otherId}
                                </button>
                                <button type='button' onClick={() => setSelected({ kind: 'edge', value: edge })}>
                                  {outgoing ? '→' : '←'} {edge.name}
                                  {edge.type === 'rule_reference' &&
                                    (edge.data?.review_status === 'confirmed' ? ' · 已确认' : ' · 待确认')}
                                </button>
                              </div>
                            );
                          })}
                        </div>
                      );
                    })}
                    {!selectedRelations.length && <p>当前视图中没有关联关系</p>}
                  </div>
                </>
              )}

              {selected.value.type === 'metric' && (
                <div className='mb-4'>
                  <OntologyReviewDetails object={selected.value} />
                </div>
              )}

              {selectedReview && (
                <div className={styles.reviewPanel}>
                  <div className='mb-2 flex items-center justify-between gap-2'>
                    <span className={styles.reviewPanelTitle}>人工审核</span>
                    <Tag
                      color={
                        selectedReview.status === 'confirmed'
                          ? 'green'
                          : selectedReview.status === 'rejected'
                            ? 'red'
                            : 'gold'
                      }
                    >
                      {selectedReview.status === 'confirmed'
                        ? '已确认'
                        : selectedReview.status === 'rejected'
                          ? '已驳回'
                          : selectedReview.required || selectedReview.object_type === 'rule_reference'
                            ? '待审核'
                            : '未审阅'}
                      {selectedReview.required ? ' · 必审' : ''}
                    </Tag>
                  </div>
                  {selectedReview.reviewer_id && (
                    <div className={`${styles.reviewMeta} mb-2`}>
                      {selectedReview.reviewer_id}
                      {selectedReview.reviewed_at ? ` · ${new Date(selectedReview.reviewed_at).toLocaleString()}` : ''}
                    </div>
                  )}
                  {onReviewObject && !hasUnsavedGraph && (
                    <>
                      <Input.TextArea
                        aria-label='审核意见'
                        autoSize={{ minRows: 2, maxRows: 4 }}
                        maxLength={2000}
                        placeholder='审核意见（驳回时请填写）'
                        value={reviewComment}
                        onChange={event => setReviewComment(event.target.value)}
                      />
                      <div className='mt-2 flex flex-wrap gap-2'>
                        <Button
                          size='small'
                          type='primary'
                          icon={<CheckCircleFilled />}
                          disabled={selectedReview.status === 'confirmed'}
                          onClick={() => void onReviewObject(selectedReview, 'confirmed', reviewComment)}
                        >
                          确认
                        </Button>
                        <Button
                          size='small'
                          danger
                          icon={<CloseCircleFilled />}
                          disabled={selectedReview.status === 'rejected' || !reviewComment.trim()}
                          onClick={() => void onReviewObject(selectedReview, 'rejected', reviewComment)}
                        >
                          驳回
                        </Button>
                        {selectedReview.status !== 'candidate' && (
                          <Button
                            size='small'
                            onClick={() => void onReviewObject(selectedReview, 'candidate', '撤回审核结论')}
                          >
                            撤回结论
                          </Button>
                        )}
                      </div>
                    </>
                  )}
                  {selectedReview.comment && <div className={styles.reviewCommentBox}>{selectedReview.comment}</div>}
                  <div className={styles.reviewHistorySection}>
                    <div className={`${styles.reviewMeta} mb-1.5 font-semibold`}>审核历史</div>
                    {selectedReviewEvents.length ? (
                      <div className='space-y-2'>
                        {selectedReviewEvents.map(event => (
                          <div key={event.event_id} className={styles.reviewMeta}>
                            <div className='flex items-center justify-between gap-2'>
                              <span className='font-semibold'>
                                {event.decision === 'confirmed'
                                  ? '确认'
                                  : event.decision === 'rejected'
                                    ? '驳回'
                                    : '撤回结论'}{' '}
                                · {event.actor_id}
                              </span>
                              <time>{new Date(event.created_at).toLocaleString()}</time>
                            </div>
                            {event.comment && <div className='mt-0.5 whitespace-pre-wrap'>{event.comment}</div>}
                          </div>
                        ))}
                      </div>
                    ) : (
                      <div className={styles.reviewMeta}>暂无审核记录</div>
                    )}
                  </div>
                </div>
              )}

              {selected.kind === 'node' && (
                <Space direction='vertical' className='w-full' size='middle'>
                  <Descriptions size='small' column={1}>
                    <Descriptions.Item label='ID'>{selected.value.id}</Descriptions.Item>
                    <Descriptions.Item label='别名'>{selected.value.aliases?.join('、') || '无'}</Descriptions.Item>
                    <Descriptions.Item label='定义'>{selected.value.description || '未填写'}</Descriptions.Item>
                    <Descriptions.Item label='来源场景'>{nodeSourceLabel(selected.value)}</Descriptions.Item>
                    {selected.value.provenance?.length ? (
                      <Descriptions.Item label='证据来源'>
                        <div className='w-full space-y-2'>
                          {selected.value.provenance.map((source, index) => (
                            <div key={`${source.scene_id}-${source.snapshot_id}-${index}`} className={styles.metaCard}>
                              <div className='font-semibold'>{source.scene_id || '人工维护'}</div>
                              {source.snapshot_id && (
                                <div className={`${styles.reviewMeta} mt-1 break-all`}>快照：{source.snapshot_id}</div>
                              )}
                              {source.section && <div className='mt-1'>章节：{source.section}</div>}
                              {source.quote && <div className='mt-1 whitespace-pre-wrap'>{source.quote}</div>}
                            </div>
                          ))}
                        </div>
                      </Descriptions.Item>
                    ) : null}
                    <Descriptions.Item label='扩展属性'>
                      <pre className={styles.codeBlock}>{stringifyData(selected.value.data)}</pre>
                    </Descriptions.Item>
                  </Descriptions>
                </Space>
              )}

              {selected.kind === 'edge' && (
                <Descriptions size='small' column={1}>
                  <Descriptions.Item label='ID'>{selected.value.id}</Descriptions.Item>
                  <Descriptions.Item label='关系'>{selected.value.name}</Descriptions.Item>
                  <Descriptions.Item label='连线来源'>{edgeOrigin(selected.value)}</Descriptions.Item>
                  {selected.value.data?.reference_field != null && (
                    <Descriptions.Item label='引用字段'>
                      {textValue(selected.value.data.reference_field)}
                    </Descriptions.Item>
                  )}
                  <Descriptions.Item label='主体'>
                    {nodeById.get(selected.value.source)?.name || selected.value.source}
                  </Descriptions.Item>
                  <Descriptions.Item label='客体'>
                    {nodeById.get(selected.value.target)?.name || selected.value.target}
                  </Descriptions.Item>
                  <Descriptions.Item label={selected.value.type === 'rule_reference' ? '规则原文' : '说明'}>
                    {selected.value.description || '未填写'}
                  </Descriptions.Item>
                  <Descriptions.Item label='基数'>
                    {textValue(selected.value.data?.cardinality, '未填写')}
                  </Descriptions.Item>
                  <Descriptions.Item label='关联粒度'>
                    {textValue(selected.value.data?.grain, '未填写')}
                  </Descriptions.Item>
                  <Descriptions.Item label='来源'>
                    {selected.value.provenance?.map(item => `${item.scene_id} / ${item.snapshot_id}`).join('；') ||
                      '人工维护'}
                  </Descriptions.Item>
                  {selected.value.provenance?.some(item => item.section || item.quote) ? (
                    <Descriptions.Item label='证据'>
                      {selected.value.provenance
                        .map(item => [item.section, item.quote].filter(Boolean).join('：'))
                        .filter(Boolean)
                        .join('；')}
                    </Descriptions.Item>
                  ) : null}
                </Descriptions>
              )}
            </div>
          </aside>
        )}
      </div>

      <div className={styles.footer}>
        <span>
          {graphPayload.visibleNodeCount}/{graphPayload.totalNodeCount} 节点 · {graphPayload.visibleEdgeCount}/
          {graphPayload.totalEdgeCount} 关系
          {graphPayload.clusters.filter(c => !c.isIsolatedGroup).length > 0 && !spatial
            ? ` · ${graphPayload.clusters.filter(c => !c.isIsolatedGroup).length} 场景星团`
            : ''}
          {graphPayload.hasSavedLayout ? ' · 已加载布局' : ''}
          {layoutDirty ? ' · 布局未保存' : ''}
        </span>
        <span>
          {spatial
            ? '3D 分层：左键旋转 · 右键平移 · 滚轮缩放 · Shift+拖拽或开启「拖节点」微调 · 双击展开径向星环'
            : '重力平面：拖拽节点感受星团弹簧引力 · 滚轮缩放 · 双击节点展开径向星环'}
        </span>
      </div>
    </div>
  );
}
