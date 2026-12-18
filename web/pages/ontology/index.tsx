import OntologyReviewDetails from '@/components/ontology/OntologyReviewDetails';
import styles from '@/components/ontology/OntologyWorkbench.module.css';
import { useInterfaceStyle } from '@/hooks/use-interface-style';
import {
  activateOntologySnapshot,
  approveOntologyRevision,
  batchReviewOntologyObjects,
  buildOntologySnapshot,
  excludeOntologyObject,
  generateOntologyFromScenes,
  getCurrentOntologyGenerationJob,
  getOntology,
  getOntologyGenerationJob,
  getOntologyGraph,
  getOntologyGraphNeighborhood,
  getOntologyNeo4jHealth,
  getOntologyReviewState,
  getOntologySnapshotSyncStatus,
  listOntologyRevisions,
  previewOntology,
  reviewOntologyObject,
  saveOntologyDraft,
  saveOntologyLayout,
  startOntologyGenerationJob,
  syncOntologySnapshot,
  validateOntologyRevision,
  type OntologyGenerationJob,
  type OntologyGraph,
  type OntologyIssue,
  type OntologyNeo4jHealth,
  type OntologyReviewItem,
  type OntologyReviewState,
  type OntologyRevision,
  type OntologySnapshot,
  type OntologySnapshotSyncStatus,
  type OntologySourceRef,
  type OntologySourceRefresh,
} from '@/utils/ontology';
import {
  AimOutlined,
  ApartmentOutlined,
  AuditOutlined,
  BranchesOutlined,
  CheckCircleFilled,
  CloseOutlined,
  CloudUploadOutlined,
  ColumnWidthOutlined,
  DatabaseOutlined,
  DiffOutlined,
  DownloadOutlined,
  FileSearchOutlined,
  FileTextOutlined,
  ReloadOutlined,
  SafetyCertificateOutlined,
  SaveOutlined,
  SyncOutlined,
  UploadOutlined,
} from '@ant-design/icons';
import type { UploadProps } from 'antd';
import { Alert, Button, Checkbox, Input, Modal, Popconfirm, Radio, Spin, Tag, Tooltip, Upload, message } from 'antd';
import dynamic from 'next/dynamic';
import { useCallback, useEffect, useState } from 'react';

const MonacoEditor = dynamic(() => import('@/components/chat/monaco-editor'), { ssr: false });
const OntologyGraphCanvas = dynamic(() => import('@/components/ontology/OntologyGraphCanvas'), { ssr: false });
const DiffEditor = dynamic(() => import('@monaco-editor/react').then(module => module.DiffEditor), { ssr: false });

type ViewMode = 'graph' | 'split' | 'document' | 'governance';
type OntologyLayer = 'business_semantics' | 'analysis_explanations' | 'mapping_governance';
type OntologyLayerView = OntologyLayer | 'all';
type BridgeReviewItem = {
  pathId?: string;
  joinRowId: string;
  name: string;
  data: Record<string, unknown>;
};

const OBJECT_TYPE_LABEL: Record<string, string> = {
  entity: '实体',
  metric: '关键指标',
  scene: '业务场景',
  rule: '澄清规则',
  analysis_dimension: '分析维度',
  analysis_path: '分析路径',
  analysis_rule: '分析规则',
  cross_scene_join: '跨场景桥接',
  rule_reference: '规则引用',
};

const LAYER_META: ReadonlyArray<{
  key: OntologyLayer;
  shortLabel: string;
  fullLabel: string;
}> = [
  { key: 'business_semantics', shortLabel: '语义', fullLabel: '业务语义层' },
  { key: 'analysis_explanations', shortLabel: '解释', fullLabel: '分析解释层' },
  { key: 'mapping_governance', shortLabel: '治理', fullLabel: '映射治理层' },
];

const stringList = (value: unknown): string[] =>
  Array.isArray(value)
    ? value.map(item => String(item ?? '').trim()).filter(Boolean)
    : typeof value === 'string'
      ? value
          .split(/[,，、;；]+/)
          .map(item => item.trim())
          .filter(Boolean)
      : [];

const missingBridgeContractFields = (
  targetType: 'node' | 'edge',
  objectType: string,
  data: Record<string, unknown> = {},
): string[] => {
  const uniqueSceneCount = new Set(stringList(data.scenes)).size;
  const relationType = String(data.relation_type ?? '').trim();
  const hasText = (value: unknown) => Boolean(String(value ?? '').trim());
  const checks: Array<[string, boolean]> = [];

  if (objectType === 'analysis_path') {
    if (relationType === 'not_comparable') {
      checks.push(
        ['至少两个不同的涉及场景', uniqueSceneCount >= 2],
        ['关系类型', Boolean(relationType)],
        ['禁止推断', stringList(data.forbidden_inferences).length > 0],
        ['证据', hasText(data.evidence)],
      );
    } else {
      checks.push(['至少两个不同的涉及场景', uniqueSceneCount >= 2], ['关系类型', Boolean(relationType)]);
      if (relationType !== 'related_but_not_equivalent') {
        checks.push(['关联键', stringList(data.join_keys).length > 0]);
      }
      checks.push(
        ['映射依据', hasText(data.mapping_source)],
        ['左右时间依据', hasText(data.left_time_basis) && hasText(data.right_time_basis)],
        ['时间对齐条件', stringList(data.time_alignment_conditions).length > 0],
        ['粒度对齐条件', stringList(data.grain_alignment).length > 0],
        ['允许分析', stringList(data.allowed_analyses).length > 0],
        ['禁止推断', stringList(data.forbidden_inferences).length > 0],
        ['证据', hasText(data.evidence)],
      );
    }
  } else if (targetType === 'edge' && objectType === 'cross_scene_join') {
    checks.push(
      ['恰好两个不同的涉及场景', uniqueSceneCount === 2],
      ['业务实体', hasText(data.entity)],
      ['关系类型', Boolean(relationType)],
      ['关联键', hasText(data.business_key) || stringList(data.join_keys).length > 0],
      ['映射依据', hasText(data.mapping_source)],
      ['左右时间依据', hasText(data.left_time_basis) && hasText(data.right_time_basis)],
      ['时间对齐条件', stringList(data.time_alignment_conditions).length > 0],
      ['粒度对齐条件', stringList(data.grain_alignment).length > 0],
      ['允许分析', stringList(data.allowed_analyses).length > 0],
      ['禁止推断', stringList(data.forbidden_inferences).length > 0],
      ['证据', hasText(data.evidence)],
    );
  }
  return checks.filter(([, present]) => !present).map(([label]) => label);
};

const issueText = (issues: OntologyIssue[]) =>
  issues
    .slice(0, 3)
    .map(issue => `${issue.line ? `第 ${issue.line} 行：` : ''}${issue.message}`)
    .join('；');

const sourceName = (source?: Partial<OntologySourceRef>) => source?.scene_name || source?.scene_id || '-';

const SCENE_JOB_STATUS_META: Record<string, { label: string; color: string }> = {
  pending: { label: '等待中', color: 'default' },
  reused: { label: '保留已有', color: 'cyan' },
  cached: { label: '命中缓存', color: 'geekblue' },
  extracting: { label: '抽取中', color: 'processing' },
  retrying: { label: '校验重试', color: 'warning' },
  done: { label: '已完成', color: 'success' },
};

const formatElapsed = (seconds: number) => {
  const whole = Math.max(0, Math.round(seconds));
  const mins = Math.floor(whole / 60);
  const secs = whole % 60;
  return mins > 0 ? `${mins} 分 ${secs} 秒` : `${secs} 秒`;
};

const buildSourceRefreshNotice = (
  revision: OntologyRevision,
  activeSources: OntologySourceRef[],
): OntologySourceRefresh | undefined => {
  const previous = new Map(revision.source_scene_snapshots.map(source => [source.scene_id, source]));
  const incoming = new Map(activeSources.map(source => [source.scene_id, source]));
  const sceneIds = Array.from(new Set([...previous.keys(), ...incoming.keys()])).sort();
  const changes: OntologySourceRefresh['changes'] = [];

  sceneIds.forEach(sceneId => {
    const before = previous.get(sceneId);
    const after = incoming.get(sceneId);
    if (!before && after) {
      changes.push({ scene_id: sceneId, kind: 'added', after });
      return;
    }
    if (before && !after) {
      changes.push({ scene_id: sceneId, kind: 'removed', before });
      return;
    }
    if (before && after && before.snapshot_id !== after.snapshot_id) {
      changes.push({ scene_id: sceneId, kind: 'changed', before, after });
    }
  });

  if (!changes.length) return undefined;
  return { pending_count: changes.length, changes, generation: null, revision };
};

const downloadMarkdown = (content: string, revision: number) => {
  const url = URL.createObjectURL(new Blob([content], { type: 'text/markdown;charset=utf-8' }));
  const anchor = document.createElement('a');
  anchor.href = url;
  anchor.download = `global_business_v${revision}.md`;
  anchor.click();
  URL.revokeObjectURL(url);
};

export default function OntologyPage() {
  const interfaceStyle = useInterfaceStyle();
  const [draft, setDraft] = useState<OntologyRevision>();
  const [active, setActive] = useState<OntologySnapshot | null>(null);
  const [markdown, setMarkdown] = useState('');
  const [graph, setGraph] = useState<OntologyGraph>();
  const [layout, setLayout] = useState<Record<string, unknown>>({});
  const [issues, setIssues] = useState<OntologyIssue[]>([]);
  const [reviewState, setReviewState] = useState<OntologyReviewState>();
  const [reviewTarget, setReviewTarget] = useState<OntologyReviewItem>();
  const [reviewComment, setReviewComment] = useState('');
  const [loading, setLoading] = useState(true);
  const [saving, setSaving] = useState(false);
  const [checking, setChecking] = useState(false);
  const [mode, setMode] = useState<ViewMode>('graph');
  const [sourceRefresh, setSourceRefresh] = useState<OntologySourceRefresh>();
  const [sourceScenes, setSourceScenes] = useState<OntologySourceRef[]>([]);
  const [knownSceneNames, setKnownSceneNames] = useState<Record<string, string>>({});
  const [lastGeneration, setLastGeneration] = useState<OntologySourceRefresh['generation']>();
  const [sourceRefreshOpen, setSourceRefreshOpen] = useState(false);
  const [generationStrategy, setGenerationStrategy] = useState<'incremental' | 'full'>('incremental');
  const [generationBaseSource, setGenerationBaseSource] = useState<'draft' | 'active'>('draft');
  const [forceReextract, setForceReextract] = useState(false);
  const [generationJob, setGenerationJob] = useState<OntologyGenerationJob>();
  const [diff, setDiff] = useState<{ original: string; modified: string }>();
  const [diffOpen, setDiffOpen] = useState(false);
  const [neo4jHealth, setNeo4jHealth] = useState<OntologyNeo4jHealth>();
  const [syncStatus, setSyncStatus] = useState<OntologySnapshotSyncStatus>();
  const [syncing, setSyncing] = useState(false);
  const [graphLayer, setGraphLayer] = useState<OntologyLayerView>('all');
  const [focusTarget, setFocusTarget] = useState<Pick<OntologyReviewItem, 'target_type' | 'target_id'> | undefined>();

  const changed = Boolean(draft && markdown !== draft.markdown);
  const clearFocusTarget = useCallback(() => setFocusTarget(undefined), []);

  const loadGraph = useCallback(async (revision: number, replaceInvalid = false) => {
    const preview = await getOntologyGraph(revision);
    setIssues(preview.issues);
    setLayout(preview.layout);
    if (preview.valid || replaceInvalid) setGraph(preview.graph);
    return preview;
  }, []);

  const refresh = useCallback(async () => {
    setLoading(true);
    try {
      const data = await getOntology();
      setDraft(data.draft);
      setActive(data.active_snapshot);
      setMarkdown(data.draft.markdown);
      setSourceScenes(data.source_scenes);
      setKnownSceneNames(data.scene_names ?? {});
      setSourceRefresh(buildSourceRefreshNotice(data.draft, data.source_scenes));
      await loadGraph(data.draft.revision, true);
      setReviewState(await getOntologyReviewState(data.draft.revision));
      try {
        const currentJob = await getCurrentOntologyGenerationJob();
        if (currentJob?.status === 'running') {
          setGenerationJob(currentJob);
        }
      } catch {
        // Ignore job-status probe errors on initial load
      }
      try {
        const health = await getOntologyNeo4jHealth();
        setNeo4jHealth(health);
        if (data.active_snapshot) {
          setSyncStatus(await getOntologySnapshotSyncStatus(data.active_snapshot.snapshot_id));
        } else {
          setSyncStatus(undefined);
        }
      } catch {
        setNeo4jHealth({ enabled: true, status: 'unavailable' });
        setSyncStatus(undefined);
      }
    } catch (error) {
      message.error(error instanceof Error ? error.message : '加载 Ontology 失败');
    } finally {
      setLoading(false);
    }
  }, [loadGraph]);

  useEffect(() => {
    void refresh();
  }, [refresh]);

  useEffect(() => {
    if (!draft || !changed) return;
    const timer = window.setTimeout(() => {
      void previewOntology(markdown)
        .then(result => {
          setIssues(result.issues);
          if (result.valid) setGraph(result.graph);
        })
        .catch(() => undefined);
    }, 700);
    return () => window.clearTimeout(timer);
  }, [changed, draft, markdown]);

  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 's') {
        event.preventDefault();
        if (changed && !saving) void save();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  });

  useEffect(() => {
    window.requestAnimationFrame(() => {
      window.requestAnimationFrame(() => window.dispatchEvent(new Event('resize')));
    });
  }, [mode]);

  const save = async () => {
    if (!draft) return;
    setSaving(true);
    try {
      const result = await saveOntologyDraft(markdown, draft.revision);
      setDraft(result);
      setMarkdown(result.markdown);
      setSourceRefresh(buildSourceRefreshNotice(result, sourceScenes));
      await loadGraph(result.revision);
      setReviewState(await getOntologyReviewState(result.revision));
      message.success('Ontology 草稿已保存');
    } catch (error) {
      message.error(error instanceof Error ? error.message : '保存失败');
    } finally {
      setSaving(false);
    }
  };

  const publish = async () => {
    if (!draft) return;
    if (changed) {
      message.warning('请先保存当前文档再发布');
      return;
    }
    if (!reviewState?.approved) {
      message.warning('请先完成关键对象审核并批准当前修订');
      return;
    }
    setSaving(true);
    try {
      const validation = await validateOntologyRevision(draft.revision);
      setDraft(validation.revision);
      setIssues(validation.issues);
      if (!validation.valid || validation.issues.length > 0) {
        message.warning('请先处理发布检查提醒再发布');
        return;
      }
      await loadGraph(validation.revision.revision, true);
      const snapshot = await buildOntologySnapshot(validation.revision.revision);
      const activeSnapshot = await activateOntologySnapshot(snapshot.snapshot_id);
      setActive(activeSnapshot);
      message.success(`Ontology v${validation.revision.revision} 已发布`);
      await refresh();
    } catch (error) {
      message.error(error instanceof Error ? error.message : '发布失败，请先处理格式提醒或场景语义文档版本变更');
    } finally {
      setSaving(false);
    }
  };

  const reviewObject = async (
    item: OntologyReviewItem,
    decision: 'confirmed' | 'rejected' | 'candidate',
    comment: string,
  ) => {
    if (!draft || changed) return;
    setSaving(true);
    try {
      const result = await reviewOntologyObject(draft.revision, {
        target_type: item.target_type,
        target_id: item.target_id,
        fingerprint: item.fingerprint,
        decision,
        comment,
      });
      setReviewState(result.review_state);
      setReviewTarget(undefined);
      await loadGraph(draft.revision, true);
      message.success(
        decision === 'confirmed' ? '对象已确认' : decision === 'rejected' ? '对象已驳回' : '已撤回审核结论',
      );
    } catch (error) {
      message.error(error instanceof Error ? error.message : '保存审核结论失败');
    } finally {
      setSaving(false);
    }
  };

  const batchConfirmPendingObjects = async (items: OntologyReviewItem[]) => {
    if (!draft || changed || !items.length) return;
    setSaving(true);
    try {
      const result = await batchReviewOntologyObjects(draft.revision, {
        items: items.map(item => ({
          target_type: item.target_type,
          target_id: item.target_id,
          fingerprint: item.fingerprint,
        })),
        decision: 'confirmed',
        comment: '批量确认关键对象通过',
      });
      setReviewState(result.review_state);
      await loadGraph(draft.revision, true);
      if (result.skipped.length > 0) {
        message.warning(
          `已批量确认 ${result.reviewed_count} 项，另有 ${result.skipped.length} 项因契约不完整或状态变化被跳过，请逐项核对`,
        );
      } else if (result.review_state.pending_count === 0) {
        message.success(`已批量确认 ${result.reviewed_count} 项关键对象，现在可以点击“批准修订”`);
      } else {
        message.success(`已批量确认 ${result.reviewed_count} 项关键对象`);
      }
    } catch (error) {
      message.error(error instanceof Error ? error.message : '批量确认失败');
    } finally {
      setSaving(false);
    }
  };

  const excludeObject = async (item: OntologyReviewItem, comment: string) => {
    if (!draft) return;
    setSaving(true);
    try {
      const result = await excludeOntologyObject(draft.revision, {
        target_type: item.target_type,
        target_id: item.target_id,
        fingerprint: item.fingerprint,
        comment,
      });
      setDraft(result.revision);
      setMarkdown(result.revision.markdown);
      setReviewState(result.review_state);
      setReviewTarget(undefined);
      await loadGraph(result.revision.revision, true);
      message.success('对象已从当前本体草稿移除；来源文档仍声明时，重新生成可能再次出现');
    } catch (error) {
      message.error(error instanceof Error ? error.message : '移除对象失败');
    } finally {
      setSaving(false);
    }
  };

  const approveRevision = async () => {
    if (!draft || changed || !reviewState?.current_content_hash) {
      message.warning(changed ? '请先保存当前文档' : '当前来源版本不可审核，请先处理来源变更');
      return;
    }
    setSaving(true);
    try {
      const result = await approveOntologyRevision(draft.revision, reviewState.current_content_hash);
      setReviewState(result.review_state);
      message.success('当前修订已批准，可以发布');
    } catch (error) {
      message.error(error instanceof Error ? error.message : '批准修订失败');
    } finally {
      setSaving(false);
    }
  };

  const compileCheck = async () => {
    setChecking(true);
    try {
      const result =
        !changed && draft ? await validateOntologyRevision(draft.revision) : await previewOntology(markdown);
      setIssues(result.issues);
      if ('revision' in result) {
        setDraft(result.revision);
        setMarkdown(result.revision.markdown);
        await loadGraph(result.revision.revision, true);
      }
      if (result.valid) {
        if (!('revision' in result)) setGraph(result.graph);
        message.success(changed ? '格式检查通过，请保存后再发布' : '发布检查通过');
      } else {
        message.warning('格式检查完成，请查看提醒');
      }
    } catch (error) {
      message.error(error instanceof Error ? error.message : '编译检查失败');
    } finally {
      setChecking(false);
    }
  };

  const syncActiveSnapshot = async () => {
    if (!active) return;
    setSyncing(true);
    try {
      const result = await syncOntologySnapshot(active.snapshot_id);
      setSyncStatus(result);
      message.success('当前本体快照已重新同步到 Neo4j');
    } catch (error) {
      message.error(error instanceof Error ? error.message : 'Neo4j 同步失败');
    } finally {
      setSyncing(false);
    }
  };

  const inspectSourceChanges = async (baseSource: 'draft' | 'active' = generationBaseSource) => {
    if (!draft) return;
    if (generationJob?.status === 'running') {
      setSourceRefreshOpen(true);
      return;
    }
    setSaving(true);
    try {
      const result = await generateOntologyFromScenes(draft.revision, false, { base_source: baseSource });
      setSourceRefresh(result);
      setLastGeneration(undefined);
      setSourceRefreshOpen(true);
    } catch (error) {
      message.error(error instanceof Error ? error.message : '获取场景语义文档版本变更失败');
    } finally {
      setSaving(false);
    }
  };

  const handleBaseSourceChange = async (nextBase: 'draft' | 'active') => {
    setGenerationBaseSource(nextBase);
    if (!draft || generationJob?.status === 'running') return;
    setSaving(true);
    try {
      const result = await generateOntologyFromScenes(draft.revision, false, { base_source: nextBase });
      setSourceRefresh(result);
    } catch (error) {
      message.error(error instanceof Error ? error.message : '加载该基线版本变更失败');
    } finally {
      setSaving(false);
    }
  };

  const applySourceChanges = async () => {
    if (!draft) return;
    if (generationJob?.status === 'running') {
      setSourceRefreshOpen(false);
      return;
    }
    setSaving(true);
    try {
      const job = await startOntologyGenerationJob({
        expected_revision: draft.revision,
        strategy: generationStrategy,
        base_source: generationBaseSource,
        force_reextract: forceReextract,
      });
      setGenerationJob(job);
      if (job.reused_existing) {
        message.info('已有正在进行的本体生成任务，已自动关联当前进度');
      } else {
        message.info('已启动后台本体生成任务，可随时查看实时进度');
      }
    } catch (error) {
      message.error(error instanceof Error ? error.message : '启动本体草稿生成任务失败');
    } finally {
      setSaving(false);
    }
  };

  const generationRunning = generationJob?.status === 'running';

  useEffect(() => {
    if (!generationRunning || !generationJob?.job_id) return;
    let cancelled = false;
    const poll = async () => {
      try {
        const latest = await getOntologyGenerationJob(generationJob.job_id);
        if (cancelled) return;
        setGenerationJob(latest);
        if (latest.status === 'succeeded') {
          const res = latest.result;
          if (res?.revision) {
            setDraft(res.revision);
            setMarkdown(res.revision.markdown);
            setSourceRefresh(undefined);
            setLastGeneration(res.generation);
            setSourceRefreshOpen(false);
            await loadGraph(res.revision.revision, true);
            setReviewState(await getOntologyReviewState(res.revision.revision));
          } else {
            await refresh();
            setSourceRefreshOpen(false);
          }
          const gen = res?.generation;
          const summary = gen
            ? `${gen.strategy === 'incremental' ? '增量更新' : '全量重建'} · 实体 ${gen.entity_count} 个，指标 ${gen.metric_count} 个，分析规则 ${gen.analysis_rule_count} 条`
            : '已根据场景语义文档生成本体草稿';
          message.success(`已生成本体草稿：${summary}`);
        } else if (latest.status === 'failed') {
          message.error(latest.error?.message || '生成本体草稿失败');
        }
      } catch {
        // Keep polling across transient network hiccups
      }
    };
    const timer = window.setInterval(() => {
      void poll();
    }, 2500);
    return () => {
      cancelled = true;
      window.clearInterval(timer);
    };
  }, [generationJob?.job_id, generationRunning, loadGraph, refresh]);

  const showDiff = async () => {
    if (!draft || !active) {
      message.info('当前没有可比较的线上版本');
      return;
    }
    setSaving(true);
    try {
      const revisions = await listOntologyRevisions();
      const online = revisions.items.find(item => item.revision === active.revision);
      if (!online) throw new Error('未找到线上版本文档');
      setDiff({ original: online.markdown, modified: markdown });
      setDiffOpen(true);
    } catch (error) {
      message.error(error instanceof Error ? error.message : '加载版本 Diff 失败');
    } finally {
      setSaving(false);
    }
  };

  const importMarkdown: UploadProps['beforeUpload'] = async file => {
    if (!file.name.toLowerCase().endsWith('.md')) {
      message.error('仅支持上传 .md 格式的本体文档');
      return Upload.LIST_IGNORE;
    }
    setMarkdown(await file.text());
    message.success(`已导入 ${file.name}`);
    return Upload.LIST_IGNORE;
  };

  const reviewBridge = (
    pathId: string | undefined,
    joinRowId: string,
    status: 'confirmed' | 'rejected' | 'candidate',
  ) => {
    const targetType = pathId ? 'node' : 'edge';
    const targetId = pathId ?? joinRowId;
    const item = reviewState?.items.find(review => review.target_type === targetType && review.target_id === targetId);
    if (!item) {
      message.warning('未找到当前桥接审核对象，请刷新图谱后重试');
      return;
    }
    void reviewObject(
      item,
      status,
      status === 'rejected' ? '审核驳回跨场景桥接' : status === 'confirmed' ? '审核确认跨场景桥接' : '撤回桥接审核结论',
    );
  };

  const locateInGraph = (targetType: 'node' | 'edge', targetId: string) => {
    setMode('graph');
    setGraphLayer('all');
    setFocusTarget({ target_type: targetType, target_id: targetId });
    window.requestAnimationFrame(() =>
      document.getElementById('ontology-graph-panel')?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }),
    );
  };

  if (loading || !draft) {
    return (
      <main className={`ask-data-page-scroll ${styles.scope} ${styles.page}`}>
        <div className='flex h-full min-h-[420px] items-center justify-center'>
          <Spin size='large' />
        </div>
      </main>
    );
  }

  const showStudio = mode !== 'governance';
  const showDocument = mode === 'document' || mode === 'split';
  const showGraph = mode === 'graph' || mode === 'split';
  const canApplySourceRefresh = Boolean(sourceRefresh) || generationRunning;
  const sourceBySceneId = new Map(sourceScenes.map(source => [source.scene_id, source]));
  const sceneNameMap: Record<string, string> = { ...knownSceneNames };
  sourceScenes.forEach(source => {
    if (source.scene_id && source.scene_name) sceneNameMap[source.scene_id] = source.scene_name;
  });
  (graph?.nodes ?? []).forEach(node => {
    if (node.type === 'scene' && node.id && node.name && node.name !== node.id) {
      sceneNameMap[node.id] = node.name;
    }
  });
  const resolveSceneName = (sceneId: string) => sceneNameMap[sceneId] || sceneId;
  const layerForNode = (type: string): OntologyLayer =>
    ['scene', 'scene_snapshot', 'result_binding', 'evidence', 'review_record', 'source_document'].includes(type)
      ? 'mapping_governance'
      : [
            'rule',
            'analysis_dimension',
            'analysis_path',
            'analysis_rule',
            'clarification_rule',
            'alignment_condition',
          ].includes(type)
        ? 'analysis_explanations'
        : 'business_semantics';
  const layerCounts = (graph?.nodes ?? []).reduce<Record<OntologyLayer, number>>(
    (counts, node) => {
      counts[layerForNode(node.type)] += 1;
      return counts;
    },
    { business_semantics: 0, analysis_explanations: 0, mapping_governance: 0 },
  );
  const reviewQueue = [...(reviewState?.items ?? [])]
    .filter(item => item.required && item.status !== 'confirmed')
    .sort((left, right) => Number(right.status === 'rejected') - Number(left.status === 'rejected'));
  const batchConfirmableItems = reviewQueue.filter(
    item =>
      item.status !== 'rejected' && item.object_type !== 'analysis_path' && item.object_type !== 'cross_scene_join',
  );
  const ruleReferenceReviews = (reviewState?.items ?? []).filter(
    item => item.object_type === 'rule_reference' && item.status !== 'confirmed',
  );
  const candidateRuleCount = ruleReferenceReviews.filter(item => item.status === 'candidate').length;
  const reviewingRuleReference = reviewTarget?.object_type === 'rule_reference';
  const reviewObjectDetails =
    reviewTarget?.object ??
    (reviewTarget?.target_type === 'node'
      ? graph?.nodes.find(node => node.id === reviewTarget.target_id)
      : graph?.edges.find(edge => edge.id === reviewTarget?.target_id));
  const reviewMissingFields =
    reviewTarget && reviewObjectDetails
      ? missingBridgeContractFields(reviewTarget.target_type, reviewTarget.object_type, reviewObjectDetails.data ?? {})
      : [];

  const pathCandidates: BridgeReviewItem[] = (graph?.nodes ?? [])
    .filter(node => node.type === 'analysis_path')
    .map(node => ({ pathId: node.id, joinRowId: `${node.id}_join`, data: node.data ?? {}, name: node.name }));
  const pathJoinIds = new Set(pathCandidates.map(item => item.joinRowId));
  const edgeCandidates = (graph?.edges ?? [])
    .filter(edge => edge.type === 'cross_scene_join' && !pathJoinIds.has(edge.id))
    .map(edge => {
      const data = edge.data ?? {};
      const split = (value: unknown) =>
        String(value ?? '')
          .split(/[,，、;；]+/)
          .map(item => item.trim())
          .filter(Boolean);
      return {
        pathId: undefined,
        joinRowId: edge.id,
        name: `${resolveSceneName(edge.source)} ↔ ${resolveSceneName(edge.target)}`,
        data: {
          ...data,
          scenes: Array.isArray(data.scenes) ? data.scenes : [edge.source, edge.target],
          join_keys: split(data.business_key),
          grain_alignment: Array.isArray(data.grain_alignment) ? data.grain_alignment : split(data.grain),
        } as Record<string, unknown>,
      };
    }) as BridgeReviewItem[];
  const bridgeCandidates = [...pathCandidates, ...edgeCandidates];
  const confirmedBridgeCount = bridgeCandidates.filter(item => item.data?.status === 'confirmed').length;
  const pendingBridgeCount = bridgeCandidates.filter(item => (item.data?.status ?? 'candidate') === 'candidate').length;
  const pendingGovernanceCount = reviewQueue.length + candidateRuleCount + pendingBridgeCount;

  const totalNodes = graph?.nodes.length ?? 0;
  const totalEdges = graph?.edges.length ?? 0;
  const markdownLines = markdown ? markdown.split('\n').length : 0;
  const activeLayerMeta = LAYER_META.find(item => item.key === graphLayer);

  const neo4jStatusLabel =
    neo4jHealth?.status === 'ready'
      ? '已连接'
      : neo4jHealth?.status === 'disabled'
        ? '未启用'
        : neo4jHealth?.status === 'unavailable'
          ? '不可用'
          : '待检查';
  const neo4jBadgeClass =
    neo4jHealth?.status === 'ready'
      ? styles.kpiBadgeSuccess
      : neo4jHealth?.status === 'unavailable'
        ? styles.kpiBadgeWarn
        : '';

  const hasAlerts =
    issues.length > 0 ||
    Boolean(reviewState?.blocking_issue) ||
    Boolean(sourceRefresh?.pending_count) ||
    Boolean(lastGeneration) ||
    generationRunning ||
    generationJob?.status === 'failed';

  const isPublishedCurrent = Boolean(
    active && active.revision === draft.revision && !changed && !sourceRefresh?.pending_count,
  );
  const showPublishGuide = !isPublishedCurrent && !generationRunning;
  const step1Done =
    !changed &&
    issues.length === 0 &&
    !reviewState?.blocking_issue &&
    !sourceRefresh?.pending_count &&
    (draft.status === 'ready' || Boolean(reviewState?.approved));
  const step1Warn =
    changed || issues.length > 0 || Boolean(reviewState?.blocking_issue) || Boolean(sourceRefresh?.pending_count);
  const step2Done = !step1Warn && reviewQueue.length === 0;
  const step3Done = Boolean(reviewState?.approved) && !changed;
  const currentStepIndex = step1Warn || !step1Done ? 1 : reviewQueue.length > 0 ? 2 : !step3Done ? 3 : 4;

  const publishGuideHint = changed
    ? '当前 Markdown 有未保存修改，请先点击“保存”，再继续校验与审核。'
    : sourceRefresh?.pending_count || reviewState?.blocking_issue
      ? '已激活场景版本已变更，请先点击“生成草稿”同步最新场景，再执行审核与发布。'
      : issues.length > 0
        ? `编译检查发现 ${issues.length} 项提醒，请先修复文档或场景定义后再审核发布。`
        : !step1Done
          ? `第 1 步：请先运行“编译检查”验证草稿格式与指标来源，再审核 ${reviewQueue.length} 项关键对象。`
          : reviewQueue.length > 0
            ? `第 2 步：还有 ${reviewQueue.length} 项必审关键对象待确认（规则候选 ${candidateRuleCount} 项不阻塞发布），支持在治理页批量确认。`
            : !step3Done
              ? `第 3 步：编译检查与必审对象均已完成，点击“批准修订”锁定当前内容后即可发布。`
              : `第 4 步：修订 v${draft.revision} 已批准就绪，点击“立即发布”即可编译快照并同步至 Neo4j 正式生效。`;

  const goToReviewQueue = () => {
    setMode('governance');
    window.requestAnimationFrame(() =>
      document.getElementById('ontology-review-section')?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }),
    );
  };

  return (
    <main className={`ask-data-page-scroll ${styles.scope} ${styles.page}`}>
      <div className={styles.container}>
        {/* Header */}
        <header className={styles.header}>
          <div className={styles.titleGroup}>
            <div className={styles.titleRow}>
              <h1 className={styles.title}>全局业务本体</h1>
              <span className={`${styles.statusPill} ${styles.statusPillMono}`}>草稿 v{draft.revision}</span>
              {active ? (
                <Tooltip title={`线上激活快照：${active.snapshot_id}`}>
                  <span className={`${styles.statusPill} ${styles.statusPillSuccess}`}>
                    <span className={styles.statusDot} />
                    已发布 v{active.revision}
                  </span>
                </Tooltip>
              ) : (
                <span className={styles.statusPill}>尚未发布</span>
              )}
              {changed && (
                <span className={`${styles.statusPill} ${styles.statusPillWarn}`}>
                  <span className={styles.statusDot} />
                  未保存修改
                </span>
              )}
            </div>
            <p className={styles.subtitle}>统一编排跨场景业务实体、指标口径与分析桥接契约</p>
          </div>

          <div className={styles.actionBar}>
            <div className={styles.utilityCluster}>
              <Tooltip title='重新加载草稿和线上版本'>
                <button
                  type='button'
                  aria-label='重新加载草稿和线上版本'
                  className={styles.utilityBtn}
                  disabled={saving}
                  onClick={() => void refresh()}
                >
                  <ReloadOutlined />
                </button>
              </Tooltip>
              <Tooltip title={active ? '查看草稿与线上版本的差异' : '当前尚无已发布的线上版本'}>
                <button
                  type='button'
                  aria-label='查看草稿与线上版本的差异'
                  className={styles.utilityBtn}
                  disabled={saving || !active}
                  onClick={() => void showDiff()}
                >
                  <DiffOutlined />
                </button>
              </Tooltip>
              <Upload accept='.md' showUploadList={false} beforeUpload={importMarkdown}>
                <Tooltip title='导入本地 Markdown 本体文档'>
                  <button type='button' aria-label='导入本地 Markdown 本体文档' className={styles.utilityBtn}>
                    <UploadOutlined />
                  </button>
                </Tooltip>
              </Upload>
              <Tooltip title='下载当前 Markdown 文档'>
                <button
                  type='button'
                  aria-label='下载当前 Markdown 文档'
                  className={styles.utilityBtn}
                  onClick={() => downloadMarkdown(markdown, draft.revision)}
                >
                  <DownloadOutlined />
                </button>
              </Tooltip>
            </div>

            <Tooltip title='读取可访问的已激活场景语义文档，支持增量更新或全量重建本体草稿；不会写回场景'>
              <span className={styles.badgeDotWrap}>
                <Button
                  icon={<BranchesOutlined />}
                  onClick={() => void inspectSourceChanges()}
                  loading={saving || generationRunning}
                >
                  {generationRunning ? '生成中...' : '生成草稿'}
                </Button>
                {Boolean(sourceRefresh?.pending_count) && !generationRunning && <span className={styles.badgeDot} />}
              </span>
            </Tooltip>

            <Button
              icon={<FileSearchOutlined />}
              onClick={() => void compileCheck()}
              loading={checking}
              disabled={saving}
            >
              编译检查
            </Button>

            <Tooltip title='快捷键 Ctrl / Cmd + S'>
              <Button icon={<SaveOutlined />} onClick={() => void save()} loading={saving} disabled={!changed}>
                保存
              </Button>
            </Tooltip>

            <span className={styles.toolbarDivider} />

            <Tooltip
              title={
                reviewState?.pending_count
                  ? `还有 ${reviewState.pending_count} 个关键对象待确认`
                  : '批准当前内容和来源快照；编辑或来源变化后需要重新批准'
              }
            >
              <Button
                icon={<CheckCircleFilled />}
                onClick={() => void approveRevision()}
                loading={saving}
                disabled={
                  saving || changed || !reviewState?.current_content_hash || Boolean(reviewState?.pending_count)
                }
              >
                {reviewState?.approved ? '已批准' : '批准修订'}
              </Button>
            </Tooltip>

            <Tooltip title={reviewState?.approved ? '发布已批准修订' : '完成关键对象审核并批准修订后才能发布'}>
              <Button
                type='primary'
                icon={<CloudUploadOutlined />}
                onClick={() => void publish()}
                loading={saving}
                disabled={!reviewState?.approved || changed}
              >
                发布
              </Button>
            </Tooltip>
          </div>
        </header>

        {/* Conditional Slim Alerts */}
        {hasAlerts && (
          <div className={styles.alertStack}>
            {issues.length > 0 && (
              <Alert
                className={styles.slimAlert}
                type='warning'
                showIcon
                message='编译检查提醒'
                description={issueText(issues)}
              />
            )}
            {reviewState?.blocking_issue && (
              <Alert
                className={styles.slimAlert}
                type='warning'
                showIcon
                message='当前来源快照不可审核'
                description={reviewState.blocking_issue.message}
              />
            )}
            {sourceRefresh?.pending_count ? (
              <Alert
                className={styles.slimAlert}
                type='info'
                showIcon
                message={`检测到 ${sourceRefresh.pending_count} 个已激活场景版本变更`}
                description='已有新的 Scene Snapshot，建议重新生成全局本体草稿，审核后再发布。'
                action={
                  <Button size='small' type='primary' onClick={() => void inspectSourceChanges()} loading={saving}>
                    查看变更
                  </Button>
                }
              />
            ) : null}
            {generationRunning && generationJob && (
              <Alert
                className={styles.slimAlert}
                type='info'
                showIcon
                message={
                  <span className='flex flex-wrap items-center gap-2'>
                    <span>
                      后台本体生成中（{generationJob.strategy === 'incremental' ? '增量更新' : '全量重建'} · 已耗时{' '}
                      {formatElapsed(generationJob.elapsed_seconds)}）
                    </span>
                    <Tag color='processing' className='m-0'>
                      {generationJob.stage_label}
                    </Tag>
                  </span>
                }
                description={
                  <div className='space-y-1.5'>
                    <div className='flex flex-wrap items-center gap-2 text-xs'>
                      <span>
                        场景进度：{generationJob.completed_scenes} / {generationJob.total_scenes}
                      </span>
                      {generationJob.stream?.phase ? (
                        <span>
                          · 模型状态：
                          {generationJob.stream.phase === 'thinking'
                            ? `深度思考中（${generationJob.stream.thinking_chars ?? 0} 字）`
                            : `输出结构化结果中（${generationJob.stream.output_chars ?? 0} 字）`}
                        </span>
                      ) : null}
                    </div>
                    <div className='flex flex-wrap gap-1.5'>
                      {generationJob.scenes.map(scene => {
                        const meta = SCENE_JOB_STATUS_META[scene.status] ?? {
                          label: scene.status,
                          color: 'default',
                        };
                        return (
                          <Tag key={scene.scene_id} color={meta.color} className='m-0'>
                            {scene.scene_name}：{meta.label}
                          </Tag>
                        );
                      })}
                    </div>
                  </div>
                }
                action={
                  <Button size='small' onClick={() => setSourceRefreshOpen(true)}>
                    查看详情
                  </Button>
                }
              />
            )}
            {generationJob?.status === 'failed' && (
              <Alert
                className={styles.slimAlert}
                type='error'
                showIcon
                closable
                onClose={() => setGenerationJob(undefined)}
                message='最近一次后台本体生成失败'
                description={generationJob.error?.message || '未知错误'}
              />
            )}
            {lastGeneration && (
              <Alert
                className={styles.slimAlert}
                type='success'
                showIcon
                closable
                onClose={() => setLastGeneration(undefined)}
                message='最近一次生成摘要'
                description={`模式：${lastGeneration.mode.toUpperCase()}${lastGeneration.strategy ? `（${lastGeneration.strategy === 'incremental' ? '增量更新' : '全量重建'}）` : ''} · 来源场景 ${lastGeneration.source_count} 个${lastGeneration.cached_scene_count ? `（复用/缓存 ${lastGeneration.cached_scene_count} 个，新抽取 ${lastGeneration.extracted_scene_count ?? 0} 个）` : ''} · 实体 ${lastGeneration.entity_count} 个 · 指标 ${lastGeneration.metric_count} 个 · 关系 ${lastGeneration.relation_count} 个 · 分析规则 ${lastGeneration.analysis_rule_count} 条${lastGeneration.inherited_review_count ? ` · 继承已审 ${lastGeneration.inherited_review_count} 项` : ''}`}
              />
            )}
          </div>
        )}

        {/* Lightweight Publish Workflow Guide */}
        {showPublishGuide && (
          <div className={styles.publishGuide} role='region' aria-label='本体发布流程引导'>
            <div className={styles.publishGuideMain}>
              <div className={styles.publishGuideSteps}>
                <button
                  type='button'
                  className={`${styles.publishStep} ${styles.publishStepClickable} ${
                    step1Warn
                      ? styles.publishStepWarn
                      : step1Done
                        ? styles.publishStepDone
                        : currentStepIndex === 1
                          ? styles.publishStepCurrent
                          : ''
                  }`}
                  onClick={() => {
                    if (changed) void save();
                    else if (sourceRefresh?.pending_count || reviewState?.blocking_issue) void inspectSourceChanges();
                    else void compileCheck();
                  }}
                >
                  <span className={styles.publishStepIndex}>{step1Done ? '✓' : '1'}</span>
                  <span>
                    {changed
                      ? '保存修改'
                      : sourceRefresh?.pending_count || reviewState?.blocking_issue
                        ? '同步场景草稿'
                        : step1Done
                          ? '校验通过'
                          : '编译检查'}
                  </span>
                </button>
                <span className={styles.publishStepArrow}>→</span>
                <button
                  type='button'
                  className={`${styles.publishStep} ${styles.publishStepClickable} ${
                    step2Done ? styles.publishStepDone : currentStepIndex === 2 ? styles.publishStepCurrent : ''
                  }`}
                  onClick={goToReviewQueue}
                >
                  <span className={styles.publishStepIndex}>{step2Done ? '✓' : '2'}</span>
                  <span>
                    审核关键对象（{reviewState?.confirmed_required_count ?? 0}/{reviewState?.required_count ?? 0}）
                  </span>
                </button>
                <span className={styles.publishStepArrow}>→</span>
                <span
                  className={`${styles.publishStep} ${
                    step3Done ? styles.publishStepDone : currentStepIndex === 3 ? styles.publishStepCurrent : ''
                  }`}
                >
                  <span className={styles.publishStepIndex}>{step3Done ? '✓' : '3'}</span>
                  <span>{step3Done ? '已批准修订' : '批准修订'}</span>
                </span>
                <span className={styles.publishStepArrow}>→</span>
                <span className={`${styles.publishStep} ${currentStepIndex === 4 ? styles.publishStepCurrent : ''}`}>
                  <span className={styles.publishStepIndex}>4</span>
                  <span>发布 v{draft.revision} 上线</span>
                </span>
              </div>
              <p className={styles.publishGuideHint}>{publishGuideHint}</p>
            </div>
            <div className={styles.publishGuideAction}>
              {changed ? (
                <Button
                  size='small'
                  type='primary'
                  icon={<SaveOutlined />}
                  loading={saving}
                  onClick={() => void save()}
                >
                  保存草稿
                </Button>
              ) : sourceRefresh?.pending_count || reviewState?.blocking_issue ? (
                <Button
                  size='small'
                  type='primary'
                  icon={<BranchesOutlined />}
                  loading={saving}
                  onClick={() => void inspectSourceChanges()}
                >
                  同步场景草稿
                </Button>
              ) : issues.length > 0 ? (
                <Button
                  size='small'
                  icon={<FileSearchOutlined />}
                  loading={checking}
                  onClick={() => void compileCheck()}
                >
                  重新检查
                </Button>
              ) : !step1Done ? (
                <Button
                  size='small'
                  type='primary'
                  icon={<FileSearchOutlined />}
                  loading={checking}
                  onClick={() => void compileCheck()}
                >
                  运行编译检查
                </Button>
              ) : reviewQueue.length > 0 ? (
                <Button size='small' type='primary' onClick={goToReviewQueue}>
                  去审核（{reviewQueue.length}）
                </Button>
              ) : !step3Done ? (
                <Button
                  size='small'
                  type='primary'
                  icon={<CheckCircleFilled />}
                  loading={saving}
                  disabled={!reviewState?.current_content_hash}
                  onClick={() => void approveRevision()}
                >
                  批准修订
                </Button>
              ) : (
                <Button
                  size='small'
                  type='primary'
                  icon={<CloudUploadOutlined />}
                  loading={saving}
                  onClick={() => void publish()}
                >
                  立即发布 v{draft.revision}
                </Button>
              )}
            </div>
          </div>
        )}

        {/* 4-Card KPI & Governance Strip */}
        <div className={styles.kpiStrip} role='region' aria-label='本体状态概览'>
          {/* Card 1: 3-Layer Scale */}
          <div className={styles.kpiCard}>
            <div className={styles.kpiTop}>
              <span className={styles.kpiLabel}>
                <span className={styles.kpiIcon}>
                  <ApartmentOutlined />
                </span>
                三层语义规模
              </span>
              <span className={styles.kpiBadge}>{syncStatus?.layer_counts ? '线上同步' : '当前草稿'}</span>
            </div>
            <div className={styles.kpiValueRow}>
              <div className={styles.kpiValue}>
                {totalNodes}
                <span className={styles.kpiValueUnit}>节点</span>
                <span className={styles.kpiValueUnit}>·</span>
                <span style={{ marginLeft: 4 }}>{totalEdges}</span>
                <span className={styles.kpiValueUnit}>关系</span>
              </div>
            </div>
            <div className={styles.layerChipRow}>
              {LAYER_META.map(({ key, shortLabel, fullLabel }) => {
                const publishedCount = syncStatus?.layer_counts?.[key];
                const count = publishedCount ? publishedCount.nodes : layerCounts[key];
                const isActive = showGraph && graphLayer === key;
                return (
                  <Tooltip
                    key={key}
                    title={`${fullLabel}：${publishedCount ? `${publishedCount.nodes} 节点 / ${publishedCount.relationships} 关系` : `${layerCounts[key]} 节点`}（点击在图谱中聚焦该层）`}
                  >
                    <button
                      type='button'
                      className={styles.layerMiniChip}
                      data-active={isActive}
                      onClick={() => {
                        if (!showGraph) setMode('graph');
                        setGraphLayer(current => (current === key ? 'all' : key));
                      }}
                    >
                      <span className={styles.layerMiniDot} data-layer={key} />
                      {shortLabel} {count}
                    </button>
                  </Tooltip>
                );
              })}
            </div>
          </div>

          {/* Card 2: Key Object Review */}
          <div
            role='button'
            tabIndex={0}
            className={`${styles.kpiCard} ${styles.kpiCardInteractive} ${mode === 'governance' ? styles.kpiCardActive : ''}`}
            onClick={() => {
              setMode('governance');
              window.requestAnimationFrame(() =>
                document
                  .getElementById('ontology-review-section')
                  ?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }),
              );
            }}
            onKeyDown={event => {
              if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault();
                setMode('governance');
              }
            }}
          >
            <div className={styles.kpiTop}>
              <span className={styles.kpiLabel}>
                <span className={styles.kpiIcon}>
                  <SafetyCertificateOutlined />
                </span>
                审核待办
              </span>
              <span
                className={`${styles.kpiBadge} ${
                  reviewQueue.some(item => item.status === 'rejected')
                    ? styles.kpiBadgeDanger
                    : reviewQueue.length
                      ? styles.kpiBadgeWarn
                      : styles.kpiBadgeSuccess
                }`}
              >
                {reviewState?.approved
                  ? '已批准'
                  : reviewQueue.length
                    ? `${reviewQueue.length} 待处理`
                    : '关键项已确认'}
              </span>
            </div>
            <div className={styles.kpiValueRow}>
              <div className={styles.kpiValue}>
                {reviewQueue.length ? (
                  <>
                    {reviewQueue.length}
                    <span className={styles.kpiValueUnit}>项关键对象待审</span>
                  </>
                ) : reviewState?.approved ? (
                  '可随时发布'
                ) : (
                  '全部必审已确认'
                )}
              </div>
            </div>
            <div className={styles.kpiSub}>
              <span>
                必审 {reviewState?.confirmed_required_count ?? 0}/{reviewState?.required_count ?? 0}
                {candidateRuleCount > 0 ? ` · 规则候选 ${candidateRuleCount}` : ''}
              </span>
              <span className={styles.kpiLink}>{reviewQueue.length ? '去审核 →' : '查看详情 →'}</span>
            </div>
          </div>

          {/* Card 3: Cross-Scene Bridges */}
          <div
            role='button'
            tabIndex={0}
            className={`${styles.kpiCard} ${styles.kpiCardInteractive}`}
            onClick={() => {
              setMode('governance');
              window.requestAnimationFrame(() =>
                document
                  .getElementById('ontology-bridges-section')
                  ?.scrollIntoView({ behavior: 'smooth', block: 'start' }),
              );
            }}
            onKeyDown={event => {
              if (event.key === 'Enter' || event.key === ' ') {
                event.preventDefault();
                setMode('governance');
              }
            }}
          >
            <div className={styles.kpiTop}>
              <span className={styles.kpiLabel}>
                <span className={styles.kpiIcon}>
                  <BranchesOutlined />
                </span>
                跨场景分析桥接
              </span>
              <span className={`${styles.kpiBadge} ${confirmedBridgeCount > 0 ? styles.kpiBadgeSuccess : ''}`}>
                {confirmedBridgeCount > 0
                  ? `${confirmedBridgeCount} 已启用`
                  : bridgeCandidates.length
                    ? '待确认'
                    : '未配置'}
              </span>
            </div>
            <div className={styles.kpiValueRow}>
              <div className={styles.kpiValue}>
                {bridgeCandidates.length ? (
                  <>
                    {confirmedBridgeCount} / {bridgeCandidates.length}
                    <span className={styles.kpiValueUnit}>条已确认</span>
                  </>
                ) : (
                  <>
                    0<span className={styles.kpiValueUnit}>条桥接路径</span>
                  </>
                )}
              </div>
            </div>
            <div className={styles.kpiSub}>
              <span>{bridgeCandidates.length ? '契约完整且确认后参与分析' : '当前草稿无跨场景路径'}</span>
              <span className={styles.kpiLink}>管理桥接 →</span>
            </div>
          </div>

          {/* Card 4: Neo4j Graph Storage */}
          <div className={styles.kpiCard}>
            <div className={styles.kpiTop}>
              <span className={styles.kpiLabel}>
                <span className={styles.kpiIcon}>
                  <DatabaseOutlined />
                </span>
                Neo4j 发布存储
              </span>
              <span className={`${styles.kpiBadge} ${neo4jBadgeClass}`}>{neo4jStatusLabel}</span>
            </div>
            <div className={styles.kpiValueRow}>
              <div className={styles.kpiValue}>
                {syncStatus ? (
                  <>
                    {syncStatus.node_count ?? 0}
                    <span className={styles.kpiValueUnit}>对象</span>
                    <span className={styles.kpiValueUnit}>·</span>
                    <span style={{ marginLeft: 4 }}>{syncStatus.relationship_count ?? 0}</span>
                    <span className={styles.kpiValueUnit}>关系</span>
                  </>
                ) : active ? (
                  <>
                    v{active.revision}
                    <span className={styles.kpiValueUnit}>线上快照</span>
                  </>
                ) : (
                  '待首次发布'
                )}
              </div>
            </div>
            <div className={styles.kpiSub}>
              {syncStatus?.sync_error ? (
                <Tooltip title={syncStatus.sync_error}>
                  <span style={{ color: 'var(--ow-danger)' }} className='truncate max-w-[180px]'>
                    同步异常：{syncStatus.sync_error}
                  </span>
                </Tooltip>
              ) : (
                <span className='truncate'>
                  {syncStatus ? `快照 ${syncStatus.snapshot_id} · ${syncStatus.status}` : '发布后同步图存储与分析快照'}
                </span>
              )}
              {active && neo4jHealth?.status === 'ready' && (
                <button
                  type='button'
                  className={styles.inlineSyncBtn}
                  disabled={syncing}
                  onClick={() => void syncActiveSnapshot()}
                >
                  <SyncOutlined spin={syncing} />
                  <span>同步</span>
                </button>
              )}
            </div>
          </div>
        </div>

        {/* Main Workbench Card */}
        <section className={styles.workbenchShell}>
          <div className={styles.workbenchHeader}>
            <div className={styles.modeTabs} role='tablist' aria-label='本体工作台视图切换'>
              <button
                type='button'
                role='tab'
                aria-selected={mode === 'graph'}
                className={styles.modeTab}
                onClick={() => setMode('graph')}
              >
                <ApartmentOutlined />
                <span>图谱工作台</span>
              </button>
              <button
                type='button'
                role='tab'
                aria-selected={mode === 'split'}
                className={styles.modeTab}
                onClick={() => setMode('split')}
              >
                <ColumnWidthOutlined />
                <span>分屏对照</span>
              </button>
              <button
                type='button'
                role='tab'
                aria-selected={mode === 'document'}
                className={styles.modeTab}
                onClick={() => setMode('document')}
              >
                <FileTextOutlined />
                <span>Markdown 文档</span>
              </button>
              <button
                type='button'
                role='tab'
                aria-selected={mode === 'governance'}
                className={styles.modeTab}
                onClick={() => setMode('governance')}
              >
                <AuditOutlined />
                <span>治理与桥接</span>
                <span className={`${styles.tabCount} ${pendingGovernanceCount === 0 ? styles.tabCountClean : ''}`}>
                  {pendingGovernanceCount}
                </span>
              </button>
            </div>

            <div className={styles.workbenchMeta}>
              {showGraph && activeLayerMeta && (
                <button type='button' className={styles.clearLayerBtn} onClick={() => setGraphLayer('all')}>
                  <span>聚焦：{activeLayerMeta.fullLabel}</span>
                  <CloseOutlined style={{ fontSize: 10 }} />
                </button>
              )}
              <span className={styles.docBadge}>global_business.md · {markdownLines} 行</span>
            </div>
          </div>

          {/* Studio View: Graph / Split / Document */}
          {showStudio && (
            <div className={`${styles.studioGrid} ${mode === 'split' ? styles.studioSplit : styles.studioSingle}`}>
              {showDocument && (
                <div className={`${styles.editorPane} ${mode === 'split' ? styles.editorPaneSplit : ''}`}>
                  {mode === 'split' && (
                    <div className={styles.paneSubheader}>
                      <span>本体 Markdown 源码</span>
                      {changed && <span style={{ color: 'var(--ow-warn)' }}>未保存更改</span>}
                    </div>
                  )}
                  <div className={styles.editorBody}>
                    <MonacoEditor
                      className={styles.editorInstance}
                      value={markdown}
                      language='markdown'
                      onChange={value => setMarkdown(value ?? '')}
                    />
                  </div>
                </div>
              )}

              {showGraph && (
                <div id='ontology-graph-panel' className={styles.graphPane}>
                  <OntologyGraphCanvas
                    embedded
                    compact={mode === 'split'}
                    graph={graph}
                    graphLayer={graphLayer}
                    onGraphLayerChange={setGraphLayer}
                    graphRevision={draft?.revision}
                    hasUnsavedGraph={changed}
                    layout={layout}
                    reviewState={reviewState}
                    onReviewObject={reviewObject}
                    onLoadNeighborhood={nodeId => getOntologyGraphNeighborhood(nodeId, draft?.revision)}
                    focusTarget={focusTarget}
                    onFocusTargetHandled={clearFocusTarget}
                    onSaveLayout={async value => {
                      await saveOntologyLayout(draft.revision, value);
                      setLayout(value);
                      message.success('节点布局已保存');
                    }}
                  />
                </div>
              )}
            </div>
          )}

          {/* Governance & Bridges View */}
          {mode === 'governance' && (
            <div className={styles.governanceView}>
              <div className={styles.governanceGrid}>
                {/* Section 1: Key Object Review Queue */}
                <div
                  id='ontology-review-section'
                  className={`${styles.govSection} ${ruleReferenceReviews.length === 0 ? styles.govSectionFull : ''}`}
                >
                  <div className={styles.govHeader}>
                    <div>
                      <h2 className={styles.govTitle}>
                        关键对象审核待办
                        <Tag color={reviewQueue.length ? 'gold' : 'green'}>
                          {reviewQueue.length ? `${reviewQueue.length} 项待处理` : '关键对象已确认'}
                        </Tag>
                      </h2>
                      <p className={styles.govDesc}>关键指标、分析路径和场景桥接需逐项确认后，方可批准并发布修订。</p>
                    </div>
                    <div className='flex flex-wrap items-center gap-2'>
                      {batchConfirmableItems.length > 0 && (
                        <Popconfirm
                          title={`确认批量通过 ${batchConfirmableItems.length} 项关键对象？`}
                          description='将统一确认当前所有待审的关键指标与场景绑定（已驳回项及不完整跨场景桥接会自动跳过）。'
                          okText='批量确认'
                          cancelText='取消'
                          onConfirm={() => void batchConfirmPendingObjects(batchConfirmableItems)}
                        >
                          <Button
                            size='small'
                            type='primary'
                            ghost
                            icon={<CheckCircleFilled />}
                            loading={saving}
                            disabled={saving || changed || !reviewState?.current_content_hash}
                          >
                            批量确认（{batchConfirmableItems.length}）
                          </Button>
                        </Popconfirm>
                      )}
                      {!reviewQueue.length && !reviewState?.approved && (
                        <Button
                          size='small'
                          type='primary'
                          icon={<CheckCircleFilled />}
                          disabled={saving || changed || !reviewState?.current_content_hash}
                          onClick={() => void approveRevision()}
                        >
                          批准当前修订
                        </Button>
                      )}
                    </div>
                  </div>

                  {reviewQueue.length ? (
                    <div className={styles.govList}>
                      {reviewQueue.map(item => (
                        <div key={`${item.target_type}:${item.target_id}`} className={styles.govItem}>
                          <div className={styles.govItemMain}>
                            <div className={styles.govItemHead}>
                              <span className={styles.govItemName}>{item.name || item.target_id}</span>
                              <Tag className='m-0'>{OBJECT_TYPE_LABEL[item.object_type] ?? item.object_type}</Tag>
                              <Tag className='m-0' color={item.status === 'rejected' ? 'red' : 'gold'}>
                                {item.status === 'rejected' ? '已驳回' : '待确认'}
                              </Tag>
                            </div>
                            <div className={styles.govItemId}>{item.target_id}</div>
                            {item.status === 'rejected' && item.comment && (
                              <div className={styles.govRejectNote}>驳回意见：{item.comment}</div>
                            )}
                          </div>
                          <div className={styles.govItemActions}>
                            <Tooltip title='在图谱中定位'>
                              <Button
                                size='small'
                                icon={<AimOutlined />}
                                onClick={() => locateInGraph(item.target_type, item.target_id)}
                              />
                            </Tooltip>
                            <Button
                              size='small'
                              type='primary'
                              ghost
                              disabled={changed || !reviewState?.current_content_hash}
                              onClick={() => {
                                setReviewTarget(item);
                                setReviewComment('');
                              }}
                            >
                              查看并审核
                            </Button>
                          </div>
                        </div>
                      ))}
                    </div>
                  ) : (
                    <div className={styles.govEmpty}>
                      <span>当前修订的所有必审关键对象均已确认，无需额外处理。</span>
                      <Button size='small' onClick={() => setMode('graph')}>
                        返回图谱视图
                      </Button>
                    </div>
                  )}
                </div>

                {/* Section 2: Rule Reference Candidates (when present) */}
                {ruleReferenceReviews.length > 0 && (
                  <div className={styles.govSection}>
                    <div className={styles.govHeader}>
                      <div>
                        <h2 className={styles.govTitle}>
                          规则引用审核
                          <Tag color='gold'>{candidateRuleCount} 项待确认</Tag>
                        </h2>
                        <p className={styles.govDesc}>审阅从分析规则或澄清规则中自动识别的对象引用连线。</p>
                      </div>
                    </div>

                    <div className={styles.govList}>
                      {ruleReferenceReviews.map(item => {
                        const edge = item.object && 'source' in item.object ? item.object : undefined;
                        const sourceLabel = graph?.nodes.find(node => node.id === edge?.source)?.name || edge?.source;
                        const targetLabel = graph?.nodes.find(node => node.id === edge?.target)?.name || edge?.target;
                        return (
                          <div key={item.target_id} className={styles.govItem}>
                            <div className={styles.govItemMain}>
                              <div className={styles.govItemHead}>
                                <span className={styles.govItemName}>
                                  {sourceLabel} → {targetLabel}
                                </span>
                                <Tag className='m-0' color={item.status === 'rejected' ? 'red' : 'gold'}>
                                  {item.status === 'rejected' ? '已驳回' : '待确认'}
                                </Tag>
                              </div>
                              <div className={styles.govItemId}>{item.target_id}</div>
                            </div>
                            <div className={styles.govItemActions}>
                              {item.status !== 'rejected' && (
                                <Tooltip title='在图谱中定位'>
                                  <Button
                                    size='small'
                                    icon={<AimOutlined />}
                                    onClick={() => locateInGraph(item.target_type, item.target_id)}
                                  />
                                </Tooltip>
                              )}
                              <Button
                                size='small'
                                disabled={changed}
                                onClick={() => {
                                  setReviewTarget(item);
                                  setReviewComment('');
                                }}
                              >
                                查看并审核
                              </Button>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  </div>
                )}

                {/* Section 3: Cross-Scene Analytical Bridges */}
                <div id='ontology-bridges-section' className={`${styles.govSection} ${styles.govSectionFull}`}>
                  <div className={styles.govHeader}>
                    <div>
                      <h2 className={styles.govTitle}>
                        跨场景分析桥接契约
                        <Tag color={confirmedBridgeCount > 0 ? 'green' : 'default'}>
                          {confirmedBridgeCount} 已确认 / {bridgeCandidates.length} 条
                        </Tag>
                      </h2>
                      <p className={styles.govDesc}>
                        候选桥接仅在本体工作台治理；状态为“已确认”且关联键、时间与粒度对齐契约完整的桥接才会进入问数后分析。
                      </p>
                    </div>
                  </div>

                  {bridgeCandidates.length ? (
                    <div className={styles.bridgeGrid}>
                      {bridgeCandidates.map(bridge => {
                        const data = bridge.data ?? {};
                        const status = String(data.status ?? 'candidate');
                        const scenes = Array.isArray(data.scenes) ? data.scenes.map(String) : [];
                        const strings = (value: unknown) => (Array.isArray(value) ? value.map(String) : []);
                        const missingFields = missingBridgeContractFields(
                          bridge.pathId ? 'node' : 'edge',
                          bridge.pathId ? 'analysis_path' : 'cross_scene_join',
                          data,
                        );
                        const canConfirm = missingFields.length === 0;
                        return (
                          <div key={bridge.joinRowId} className={styles.bridgeCard}>
                            <div className={styles.bridgeCardTop}>
                              <div className={styles.bridgeTitleGroup}>
                                <span className={styles.bridgeName}>{bridge.name}</span>
                                <Tag
                                  className='m-0'
                                  color={status === 'confirmed' ? 'green' : status === 'rejected' ? 'red' : 'gold'}
                                >
                                  {status === 'confirmed' ? '已确认' : status === 'rejected' ? '已驳回' : '待审核'}
                                </Tag>
                                {data.relation_type ? <Tag className='m-0'>{String(data.relation_type)}</Tag> : null}
                              </div>
                              <div className='flex items-center gap-1.5'>
                                <Tooltip title='在图谱中定位'>
                                  <Button
                                    size='small'
                                    icon={<AimOutlined />}
                                    onClick={() =>
                                      locateInGraph(bridge.pathId ? 'node' : 'edge', bridge.pathId ?? bridge.joinRowId)
                                    }
                                  />
                                </Tooltip>
                                {status !== 'confirmed' && (
                                  <Tooltip
                                    title={
                                      canConfirm
                                        ? '写入已确认状态，保存并发布后进入默认分析'
                                        : `缺少必要的分析契约信息：${missingFields.join('、')}`
                                    }
                                  >
                                    <span>
                                      <Button
                                        size='small'
                                        type='primary'
                                        disabled={!canConfirm}
                                        onClick={() => reviewBridge(bridge.pathId, bridge.joinRowId, 'confirmed')}
                                      >
                                        确认桥接
                                      </Button>
                                    </span>
                                  </Tooltip>
                                )}
                                {status === 'confirmed' ? (
                                  <Button
                                    size='small'
                                    onClick={() => reviewBridge(bridge.pathId, bridge.joinRowId, 'candidate')}
                                  >
                                    撤回确认
                                  </Button>
                                ) : status !== 'rejected' ? (
                                  <Button
                                    size='small'
                                    danger
                                    onClick={() => reviewBridge(bridge.pathId, bridge.joinRowId, 'rejected')}
                                  >
                                    驳回
                                  </Button>
                                ) : null}
                              </div>
                            </div>

                            <div className={styles.bridgeMetaGrid}>
                              <div className={styles.bridgeField}>
                                <div className={styles.bridgeFieldLabel}>涉及场景</div>
                                <div className={styles.bridgeFieldValue}>
                                  {scenes.map(resolveSceneName).join(' 、 ') || '未填写'}
                                </div>
                              </div>
                              <div className={styles.bridgeField}>
                                <div className={styles.bridgeFieldLabel}>关联键</div>
                                <div className={styles.bridgeFieldValue}>
                                  {strings(data.join_keys).join(' 、 ') || '未填写'}
                                </div>
                              </div>
                              <div className={styles.bridgeField}>
                                <div className={styles.bridgeFieldLabel}>时间基准映射</div>
                                <div className={styles.bridgeFieldValue}>
                                  {String(data.left_time_basis || '未填写')} →{' '}
                                  {String(data.right_time_basis || '未填写')}
                                </div>
                              </div>
                              <div className={styles.bridgeField}>
                                <div className={styles.bridgeFieldLabel}>映射依据</div>
                                <div className={styles.bridgeFieldValue}>{String(data.mapping_source || '未填写')}</div>
                              </div>
                              <div className={styles.bridgeField}>
                                <div className={styles.bridgeFieldLabel}>时间对齐条件</div>
                                <div className={styles.bridgeFieldValue}>
                                  {strings(data.time_alignment_conditions).join(' ； ') || '未填写'}
                                </div>
                              </div>
                              <div className={styles.bridgeField}>
                                <div className={styles.bridgeFieldLabel}>粒度对齐条件</div>
                                <div className={styles.bridgeFieldValue}>
                                  {strings(data.grain_alignment).join(' ； ') || '未填写'}
                                </div>
                              </div>
                              <div className={`${styles.bridgeField} ${styles.bridgeFieldFull}`}>
                                <div className={styles.bridgeFieldLabel}>允许分析</div>
                                <div className={styles.bridgeFieldValue}>
                                  {strings(data.allowed_analyses).join(' ； ') || '未填写'}
                                </div>
                              </div>
                            </div>

                            {strings(data.forbidden_inferences).length > 0 && (
                              <div className={styles.bridgeForbidden}>
                                <strong>禁止推断：</strong>
                                {strings(data.forbidden_inferences).join(' ； ')}
                              </div>
                            )}

                            {data.evidence ? (
                              <div className={styles.bridgeEvidence}>来源证据：{String(data.evidence)}</div>
                            ) : null}
                          </div>
                        );
                      })}
                    </div>
                  ) : (
                    <div className={styles.govEmpty}>
                      <span>
                        当前草稿暂无跨场景分析桥接路径；可在多个激活场景生成本体草稿或手动在 Markdown 中声明。
                      </span>
                    </div>
                  )}
                </div>
              </div>
            </div>
          )}
        </section>
      </div>

      {/* Modal 1: Generate Draft from Active Scenes */}
      <Modal
        className={styles.scope}
        title='从场景语义文档生成本体草稿'
        open={sourceRefreshOpen}
        onCancel={() => setSourceRefreshOpen(false)}
        onOk={() => void applySourceChanges()}
        okText={
          generationRunning ? '后台继续运行' : generationStrategy === 'incremental' ? '增量生成草稿' : '全量重新生成'
        }
        okButtonProps={{ loading: saving, disabled: !canApplySourceRefresh || saving }}
        cancelText='关闭'
      >
        <div className='space-y-3'>
          <p className={styles.modalSubtext}>
            使用 LLM 读取已激活场景语义文档，生成面向查数后分析的全局业务本体草稿。不会写回场景。
          </p>
          {!generationRunning && (
            <div className='space-y-2.5'>
              <div>
                <div className={styles.modalSectionLabel}>生成策略</div>
                <Radio.Group
                  value={generationStrategy}
                  onChange={event => setGenerationStrategy(event.target.value)}
                  className='mt-1 flex flex-col gap-1.5'
                >
                  <Radio value='incremental'>
                    <strong>增量更新（推荐）</strong>
                    ：保留未变更场景的既有本体对象与已确认审核记录，仅抽取新增/变更场景并增量整合跨场景桥接
                  </Radio>
                  <Radio value='full'>
                    <strong>全量重新生成</strong>
                    ：基于全部已激活场景从头归并全局本体（未变更场景仍会复用单场景抽取缓存）
                  </Radio>
                </Radio.Group>
              </div>
              {active && active.revision !== draft.revision && (
                <div>
                  <div className={styles.modalSectionLabel}>基线版本</div>
                  <Radio.Group
                    value={generationBaseSource}
                    onChange={event => void handleBaseSourceChange(event.target.value)}
                    className='mt-1 flex flex-wrap gap-3'
                  >
                    <Radio value='draft'>基于当前草稿（v{draft.revision}）</Radio>
                    <Radio value='active'>基于线上已发布版本（v{active.revision}）</Radio>
                  </Radio.Group>
                </div>
              )}
              <Checkbox checked={forceReextract} onChange={event => setForceReextract(event.target.checked)}>
                忽略单场景抽取缓存，强制重新抽取目标场景
              </Checkbox>
            </div>
          )}
          {generationRunning && generationJob && (
            <Alert
              type='info'
              showIcon
              message={`后台任务运行中 · 已耗时 ${formatElapsed(generationJob.elapsed_seconds)}`}
              description={
                <div className='space-y-2'>
                  <div>当前阶段：{generationJob.stage_label}</div>
                  {generationJob.stream?.phase ? (
                    <div className='text-xs'>
                      模型状态（{generationJob.stream.model || '默认模型'}）：
                      {generationJob.stream.phase === 'thinking'
                        ? `深度思考中（${generationJob.stream.thinking_chars ?? 0} 字）`
                        : `输出结构化结果中（${generationJob.stream.output_chars ?? 0} 字）`}
                    </div>
                  ) : null}
                  <div className='flex flex-wrap gap-1.5'>
                    {generationJob.scenes.map(scene => {
                      const meta = SCENE_JOB_STATUS_META[scene.status] ?? {
                        label: scene.status,
                        color: 'default',
                      };
                      return (
                        <Tag key={scene.scene_id} color={meta.color} className='m-0'>
                          {scene.scene_name}：{meta.label}
                        </Tag>
                      );
                    })}
                  </div>
                  <div className='text-xs opacity-80'>
                    可关闭此弹窗继续浏览，系统会在后台单飞执行，完成后自动刷新图谱。
                  </div>
                </div>
              }
            />
          )}
          {sourceScenes.length > 0 && (
            <div className='space-y-2'>
              <div className={styles.modalSectionLabel}>已激活来源（{sourceScenes.length}）</div>
              {sourceScenes.map(source => {
                const label = sourceName(source);
                return (
                  <div key={`${source.scene_id}-${source.snapshot_id}`} className={styles.sourceModalCard}>
                    <div className={styles.sourceModalTitle}>{label}</div>
                    {label !== source.scene_id && <div className={styles.sourceModalMeta}>ID：{source.scene_id}</div>}
                    <div className={styles.sourceModalMeta}>
                      revision {source.revision_id || '-'} · {source.semantic_md_hash?.slice(0, 18) || '-'}
                    </div>
                  </div>
                );
              })}
            </div>
          )}
          {sourceRefresh?.pending_count ? (
            <div className='space-y-2'>
              <div className={styles.modalSectionLabel}>版本变更（{sourceRefresh.pending_count}）</div>
              {sourceRefresh.changes.map(change => {
                const source = sourceBySceneId.get(change.scene_id) ?? change.after ?? change.before ?? change;
                const label = sourceName(source);
                return (
                  <div key={change.scene_id} className={styles.sourceModalCard}>
                    <div className='flex items-center gap-2'>
                      <strong className={styles.sourceModalTitle}>{label}</strong>
                      <Tag
                        className='m-0'
                        color={change.kind === 'added' ? 'green' : change.kind === 'removed' ? 'red' : 'blue'}
                      >
                        {change.kind === 'added' ? '新增' : change.kind === 'removed' ? '移除' : '已更新'}
                      </Tag>
                    </div>
                    {label !== change.scene_id && <div className={styles.sourceModalMeta}>ID：{change.scene_id}</div>}
                    {change.before?.snapshot_id && (
                      <div className={styles.sourceModalMeta}>原版本：{change.before.snapshot_id}</div>
                    )}
                    {change.after?.snapshot_id && (
                      <div className={styles.sourceModalMeta}>当前版本：{change.after.snapshot_id}</div>
                    )}
                  </div>
                );
              })}
            </div>
          ) : (
            <p className={styles.modalSubtext}>
              当前草稿已记录所有可访问的已激活场景语义文档版本；如需刷新内容，可以继续重新生成草稿。
            </p>
          )}
        </div>
      </Modal>

      {/* Modal 2: Review Object */}
      <Modal
        className={styles.scope}
        title={`审核对象：${reviewTarget?.name || reviewTarget?.target_id || ''}`}
        open={Boolean(reviewTarget)}
        bodyStyle={{ maxHeight: '75vh', overflowY: 'auto' }}
        onCancel={() => setReviewTarget(undefined)}
        width={760}
        footer={null}
      >
        {reviewObjectDetails ? (
          <OntologyReviewDetails object={reviewObjectDetails} sceneNames={sceneNameMap} />
        ) : (
          <Alert type='warning' message='当前对象详情不可用，请刷新后重新审核。' />
        )}
        {reviewMissingFields.length > 0 && (
          <Alert
            className='mt-4'
            type='warning'
            showIcon
            message={`缺少必要的分析契约信息：${reviewMissingFields.join('、')}`}
            description='请在 Markdown 文档中补齐缺失字段并保存后再确认，或填写原因后选择“不纳入本体”。'
          />
        )}
        {!reviewingRuleReference && (
          <Alert
            className='mt-4'
            type='info'
            showIcon
            message='驳回与不纳入的区别'
            description='驳回会保留对象并要求修改；不纳入本体会从当前草稿删除对象及关联引用。两种操作都需要填写原因。'
          />
        )}
        <Input.TextArea
          className='mt-4'
          aria-label='审核意见'
          autoSize={{ minRows: 3, maxRows: 6 }}
          placeholder='审核意见（驳回或不纳入本体时必填）'
          value={reviewComment}
          maxLength={2000}
          onChange={event => setReviewComment(event.target.value)}
        />
        <div className='mt-4 flex flex-wrap gap-2'>
          <Tooltip
            title={
              reviewMissingFields.length > 0 ? `缺少必要的分析契约信息：${reviewMissingFields.join('、')}` : undefined
            }
          >
            <span>
              <Button
                type='primary'
                loading={saving}
                disabled={!reviewObjectDetails || changed || reviewMissingFields.length > 0}
                onClick={() => reviewTarget && void reviewObject(reviewTarget, 'confirmed', reviewComment)}
              >
                确认
              </Button>
            </span>
          </Tooltip>
          <Button
            danger
            loading={saving}
            disabled={!reviewObjectDetails || changed || !reviewComment.trim()}
            onClick={() => reviewTarget && void reviewObject(reviewTarget, 'rejected', reviewComment)}
          >
            驳回
          </Button>
          {reviewingRuleReference && reviewTarget?.status === 'rejected' && (
            <Button disabled={saving || changed} onClick={() => void reviewObject(reviewTarget, 'candidate', '')}>
              恢复待确认
            </Button>
          )}
          {!reviewingRuleReference && (
            <Popconfirm
              title='确认将对象从当前本体草稿移除？'
              okText='移除'
              cancelText='取消'
              onConfirm={() => reviewTarget && void excludeObject(reviewTarget, reviewComment)}
            >
              <Button
                danger
                type='primary'
                ghost
                loading={saving}
                disabled={!reviewObjectDetails || changed || !reviewComment.trim()}
              >
                不纳入本体
              </Button>
            </Popconfirm>
          )}
          <Button
            icon={<AimOutlined />}
            disabled={reviewingRuleReference && reviewTarget?.status === 'rejected'}
            onClick={() => {
              if (!reviewTarget) return;
              const target = reviewTarget;
              setReviewTarget(undefined);
              locateInGraph(target.target_type, target.target_id);
            }}
          >
            在图谱中定位
          </Button>
        </div>
      </Modal>

      {/* Modal 3: Draft vs Online Diff */}
      <Modal
        className={styles.scope}
        title='草稿与线上版本 Diff'
        open={diffOpen}
        onCancel={() => setDiffOpen(false)}
        footer={null}
        width={1040}
      >
        {diff && (
          <div>
            <Alert
              className='mb-3'
              type='info'
              showIcon
              message={
                <span className='flex flex-wrap items-center gap-x-4 gap-y-1'>
                  <span>
                    <Tag color='red'>红色</Tag>线上版本有，草稿中已删除
                  </span>
                  <span>
                    <Tag color='green'>绿色</Tag>草稿新增，线上版本中没有
                  </span>
                </span>
              }
            />
            <div className='mb-2 grid grid-cols-2 gap-3'>
              <div className={styles.diffColumnHeader}>左侧：线上版本（v{active?.revision} 已发布）</div>
              <div className={styles.diffColumnHeader}>右侧：当前草稿（v{draft.revision} 待审核/发布）</div>
            </div>
            <DiffEditor
              height='65vh'
              language='markdown'
              theme={interfaceStyle === 'slate' ? 'vs-dark' : 'light'}
              original={diff.original}
              modified={diff.modified}
              options={{ readOnly: true, minimap: { enabled: false }, renderSideBySide: true }}
            />
          </div>
        )}
      </Modal>
    </main>
  );
}
