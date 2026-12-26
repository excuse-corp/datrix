import { ChatContext } from '@/app/chat-context';
import { useReactRunManager } from '@/app/react-run-manager';
import {
  HomeScenePillBar,
  MAX_SELECTED_ASK_DATA_SCENES,
  SceneCatalogDrawer,
  ScenePickerToolbarButton,
  SelectedSceneTags,
} from '@/components/ask-data/HomeScenePicker';
import ModelSelector from '@/components/chat/header/model-selector';
import { useInterfaceStyle } from '@/hooks/use-interface-style';
import { ColumnAnalysis, PreprocessingResult, analyzeDataset } from '@/new-components/analysis';
import { ChartConfig, ChartType } from '@/new-components/charts';
import ContextUsageBar from '@/new-components/chat/content/ContextUsageBar';
import ManusLeftPanel, {
  ExecutionStep as ManusExecutionStep,
  StepType,
  ThinkingSection,
} from '@/new-components/chat/content/ManusLeftPanel';
import ManusRightPanel, {
  ActiveStepInfo,
  ExecutionOutput as ManusExecutionOutput,
  PanelView,
} from '@/new-components/chat/content/ManusRightPanel';
import { MessagePart, ToolPart, ToolStatus } from '@/new-components/chat/content/OpenCodeSessionTurn';
import QuestionDock from '@/new-components/chat/content/QuestionDock';
import TaskPlanCard, { TaskItem } from '@/new-components/chat/content/TaskPlanCard';
import ConfirmDialog from '@/new-components/connector/ConfirmDialog';
import { AttachedConnector, ConnectorInstance } from '@/new-components/connector/types';
import { useConfirmPolling } from '@/new-components/connector/useConfirmPolling';
import FromTaskBanner from '@/new-components/scheduled-task/FromTaskBanner';
import {
  listCapabilities,
  listScenes,
  type AskDataQueryResponse,
  type Capability,
  type SceneSummary,
} from '@/utils/ask-data';
import axios from '@/utils/ctx-axios';
import { isSlateLightStyle, isSlateStyle, isWorkbenchStyle } from '@/utils/interface-style';
import {
  ArrowUpOutlined,
  BarChartOutlined,
  CheckCircleFilled,
  CodeOutlined,
  FileExcelOutlined,
  FileImageOutlined,
  FileOutlined,
  FilePptOutlined,
  FileTextOutlined,
  LeftOutlined,
  PaperClipOutlined,
  PieChartOutlined,
  PlusOutlined,
  RightOutlined,
  SearchOutlined,
  StopOutlined,
  TableOutlined,
  ThunderboltOutlined,
  UploadOutlined,
} from '@ant-design/icons';
import { useRequest } from 'ahooks';
import { Button, ConfigProvider, Dropdown, Input, Popover, Spin, Tag, Tooltip, Upload, message } from 'antd';
import { NextPage } from 'next';
import Image from 'next/image';
import { useRouter } from 'next/router';
import { useCallback, useContext, useEffect, useMemo, useRef, useState, type CSSProperties } from 'react';
import { useTranslation } from 'react-i18next';

const MAX_CHAT_UPLOAD_FILES = 5;
const MAX_CHAT_UPLOAD_FILE_SIZE_BYTES = 30 * 1024 * 1024;
const RIGHT_PANEL_WIDTH_STORAGE_KEY = 'datrix.chat.right-panel-width.v1';
const DEFAULT_RIGHT_PANEL_WIDTH = 420;
const MIN_RIGHT_PANEL_WIDTH = 320;
const MAX_RIGHT_PANEL_WIDTH = 720;
const MIN_CHAT_PANEL_WIDTH = 360;
const PANEL_DIVIDER_WIDTH = 8;

const getAvailableRightPanelWidth = (workspace: HTMLElement) => {
  const styles = window.getComputedStyle(workspace);
  const horizontalPadding = parseFloat(styles.paddingLeft) + parseFloat(styles.paddingRight);
  return Math.max(
    0,
    Math.min(
      MAX_RIGHT_PANEL_WIDTH,
      workspace.clientWidth - horizontalPadding - MIN_CHAT_PANEL_WIDTH - PANEL_DIVIDER_WIDTH,
    ),
  );
};

const generateUUID = () => {
  return 'xxxxxxxx-xxxx-4xxx-yxxx-xxxxxxxxxxxx'.replace(/[xy]/g, function (c) {
    const r = (Math.random() * 16) | 0;
    const v = c === 'x' ? r : (r & 0x3) | 0x8;
    return v.toString(16);
  });
};

const cleanFinalContent = (text: string): string => {
  let cleaned = text.replace(/\\n/g, '\n').trim();
  cleaned = cleaned.replace(/\n{3,}/g, '\n\n');
  cleaned = cleaned.replace(/"\s*\}\s*$/, '').trim();
  // Strip raw ReAct prefixes that may leak from the backend
  cleaned = cleaned.replace(/^(Thought|Action|Action Input|Observation|Phase):\s*/gm, '').trim();
  return cleaned;
};

const getAskDataSceneResults = (resultPayload: any): any[] => {
  if (!resultPayload || typeof resultPayload !== 'object') return [];
  if (Array.isArray(resultPayload.scenes)) return resultPayload.scenes;
  if (Array.isArray(resultPayload.results)) return resultPayload.results;
  if (Array.isArray(resultPayload.scene_summaries)) return resultPayload.scene_summaries;
  return [];
};

type AskDataSceneNameLookup = Record<string, string>;

const INTERNAL_SCENE_ID_REGEX = /scene_[a-zA-Z0-9_-]+/;

const textValue = (value: unknown): string => (typeof value === 'string' && value.trim() ? value.trim() : '');

const extractErrorText = (value: unknown): string => {
  if (typeof value === 'string') return value.trim();
  if (value && typeof value === 'object') {
    const record = value as Record<string, unknown>;
    const msg = textValue(record.message) || textValue(record.detail) || textValue(record.error);
    if (msg) return msg;
    try {
      return JSON.stringify(value);
    } catch {
      return String(value);
    }
  }
  return '';
};

const getAskDataSceneId = (scene?: any): string => {
  const sceneId = textValue(scene?.scene_id);
  if (sceneId) return sceneId;
  const taskId = textValue(scene?.task_id);
  if (!taskId) return '';
  return taskId.match(INTERNAL_SCENE_ID_REGEX)?.[0] || taskId;
};

const getAskDataStageSceneId = (stage?: unknown, title?: unknown, detail?: unknown): string => {
  const source = [stage, title, detail].map(textValue).filter(Boolean).join('\n');
  const internalSceneId = source.match(INTERNAL_SCENE_ID_REGEX)?.[0];
  if (internalSceneId) return internalSceneId;

  const stageText = textValue(stage);
  return stageText.match(/^(?:subagent|sql-gen|sql-exec)-(.+)$/)?.[1] || '';
};

const getAskDataSceneName = (scene?: any, sceneNameById: AskDataSceneNameLookup = {}): string => {
  const sceneId = getAskDataSceneId(scene);
  return (
    textValue(scene?.name) ||
    textValue(scene?.scene_name) ||
    textValue(scene?.display_name) ||
    (sceneId ? sceneNameById[sceneId] : '') ||
    sceneId ||
    '业务场景'
  );
};

const escapeRegExp = (value: string): string => value.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

const replaceAskDataSceneId = (text: string, sceneId: string, sceneName: string): string => {
  if (!sceneId || !sceneName || sceneId === sceneName) return text;
  return text.replace(new RegExp(escapeRegExp(sceneId), 'g'), sceneName);
};

const replaceAskDataSceneIdsWithNames = (value: string, sceneNameById: AskDataSceneNameLookup = {}): string => {
  return Object.entries(sceneNameById).reduce(
    (text, [sceneId, sceneName]) => replaceAskDataSceneId(text, sceneId, sceneName),
    value,
  );
};

const buildAskDataSceneNameLookup = (
  resultPayload: any,
  baseLookup: AskDataSceneNameLookup = {},
): AskDataSceneNameLookup => {
  const lookup: AskDataSceneNameLookup = { ...baseLookup };
  const addScene = (scene: any) => {
    const sceneId = getAskDataSceneId(scene);
    if (!sceneId) return;
    const sceneName = getAskDataSceneName(scene, lookup);
    if (sceneName && sceneName !== sceneId) lookup[sceneId] = sceneName;
  };

  getAskDataSceneResults(resultPayload).forEach(addScene);
  if (Array.isArray(resultPayload?.results)) resultPayload.results.forEach(addScene);
  if (Array.isArray(resultPayload?.scenes)) resultPayload.scenes.forEach(addScene);
  if (Array.isArray(resultPayload?.scene_summaries)) resultPayload.scene_summaries.forEach(addScene);
  return lookup;
};

const normalizeAskDataVisibleText = (
  value: string | undefined,
  sceneNameById: AskDataSceneNameLookup = {},
  sceneId?: string,
): string | undefined => {
  if (!value) return value;
  const namedSceneId = sceneId || getAskDataStageSceneId(undefined, value, undefined);
  const namedSceneName = namedSceneId ? sceneNameById[namedSceneId] : '';
  const replaced = namedSceneName ? replaceAskDataSceneId(value, namedSceneId, namedSceneName) : value;
  return replaceAskDataSceneIdsWithNames(replaced, sceneNameById);
};

const hasAskDataSceneReference = (...values: unknown[]): boolean =>
  values.some(value => typeof value === 'string' && INTERNAL_SCENE_ID_REGEX.test(value));

const getAskDataStageDisplay = (stage?: unknown, sceneNameById: AskDataSceneNameLookup = {}): string => {
  const stageText = textValue(stage);
  if (!stageText) return '';
  if (stageText === 'combine') return '合并查数结果';
  if (stageText === 'query') return '业务问数';
  if (stageText === 'routing') return '业务场景语义选择';
  if (stageText === 'planning') return '业务场景规划';
  if (stageText === 'sql_gen') return 'SQL 生成';
  if (stageText === 'sql_exec') return 'SQL 执行';
  if (stageText === 'formatting') return '查询结果整理';
  if (stageText === 'querying') return '场景 SQL 执行';

  const sceneId = getAskDataStageSceneId(stageText);
  const sceneName = sceneId ? sceneNameById[sceneId] || sceneId : '';
  if (stageText.startsWith('subagent-')) return sceneName ? `场景子 Agent：${sceneName}` : '场景子 Agent';
  if (stageText.startsWith('sql-gen-')) return sceneName ? `SQL 生成：${sceneName}` : 'SQL 生成';
  if (stageText.startsWith('sql-exec-')) return sceneName ? `SQL 执行：${sceneName}` : 'SQL 执行';
  return replaceAskDataSceneIdsWithNames(stageText, sceneNameById);
};

const normalizeAskDataOutputContent = (content: any, sceneNameById: AskDataSceneNameLookup = {}): any => {
  if (typeof content === 'string') return replaceAskDataSceneIdsWithNames(content, sceneNameById);
  return content;
};

const isAskDataStageStep = (step?: Partial<ExecutionStep> | null): boolean =>
  String(step?.action || '').toLowerCase() === 'ask_data_stage' || String(step?.id || '').startsWith('ask-data-');

const formatAskDataStageOutput = (
  stage: {
    stage?: string;
    title?: string;
    detail?: string;
    status?: string;
    duration_ms?: number;
    scene?: any;
    resultPayload?: any;
    error?: any;
  },
  sceneNameById: AskDataSceneNameLookup = {},
): string => {
  const lines: string[] = [];
  const scene = stage.scene;
  const stageSceneId = getAskDataStageSceneId(stage.stage, stage.title, stage.detail) || getAskDataSceneId(scene);
  const stageSceneName =
    textValue(scene?.name) ||
    textValue(scene?.scene_name) ||
    textValue(scene?.display_name) ||
    (stageSceneId ? sceneNameById[stageSceneId] : '');
  const localSceneNameById =
    stageSceneId && stageSceneName && stageSceneName !== stageSceneId
      ? { ...sceneNameById, [stageSceneId]: stageSceneName }
      : sceneNameById;
  const title = normalizeAskDataVisibleText(stage.title, localSceneNameById, stageSceneId) || 'AskData 阶段';
  const status = stage.status || stage.scene?.status || stage.resultPayload?.status;
  lines.push(`### ${title}`);
  if (stage.stage) lines.push(`- 阶段：\`${getAskDataStageDisplay(stage.stage, localSceneNameById)}\``);
  if (status) lines.push(`- 状态：\`${status}\``);
  if (typeof stage.duration_ms === 'number') lines.push(`- 耗时：${(stage.duration_ms / 1000).toFixed(2)} 秒`);
  const detail = normalizeAskDataVisibleText(stage.detail, localSceneNameById, stageSceneId);
  if (detail) lines.push(`- 说明：${detail}`);

  if (scene && typeof scene === 'object') {
    const sceneName = getAskDataSceneName(scene, localSceneNameById);
    if (sceneName) lines.push(`- 场景：\`${sceneName}\``);
    if (scene.snapshot_id) lines.push(`- Snapshot：\`${scene.snapshot_id}\``);
    if (scene.row_count !== undefined) lines.push(`- 返回行数：${scene.row_count}`);
    if (scene.truncated !== undefined) lines.push(`- 是否截断：${scene.truncated ? '是' : '否'}`);
    if (Array.isArray(scene.columns) && scene.columns.length) {
      lines.push(`- 返回字段：${scene.columns.map((col: any) => `\`${col?.name || col?.key || col}\``).join('、')}`);
    }
    if (Array.isArray(scene.warnings) && scene.warnings.length) {
      lines.push(`- 警告：${scene.warnings.map((item: any) => extractErrorText(item) || String(item)).join('；')}`);
    }
    const errorText = extractErrorText(scene.error) || textValue(scene.message) || textValue(scene.error_message);
    if (errorText) lines.push(`- 错误：${errorText}`);
  }

  const resultPayload = stage.resultPayload;
  if (resultPayload && typeof resultPayload === 'object') {
    if (resultPayload.query_id) lines.push(`- Query ID：\`${resultPayload.query_id}\``);
    if (resultPayload.request_id) lines.push(`- Request ID：\`${resultPayload.request_id}\``);
    if (resultPayload.status) lines.push(`- 查询状态：\`${resultPayload.status}\``);
    if (resultPayload.result_count !== undefined) lines.push(`- 成功任务数：${resultPayload.result_count}`);
    if (resultPayload.error_count !== undefined) lines.push(`- 失败任务数：${resultPayload.error_count}`);
  }
  const stageError = extractErrorText(stage.error);
  if (stageError) lines.push(`- 错误：${stageError}`);
  return lines.join('\n');
};

const buildAskDataStageOutput = (
  stage: {
    stage?: string;
    title?: string;
    detail?: string;
    status?: string;
    duration_ms?: number;
    scene?: any;
    resultPayload?: any;
    error?: any;
  },
  sceneNameById: AskDataSceneNameLookup = {},
): ExecutionOutput[] => [
  {
    output_type: 'markdown',
    content: formatAskDataStageOutput(stage, sceneNameById),
  },
];

const buildAskDataResultOutputs = (
  resultPayload: AskDataQueryResponse,
  sceneNameById: AskDataSceneNameLookup = {},
): ExecutionOutput[] => {
  const nestedData = resultPayload.data && typeof resultPayload.data === 'object' ? resultPayload.data : {};
  const combined = resultPayload.combined || (nestedData as any).combined;
  const sceneResults = getAskDataSceneResults(resultPayload).length
    ? getAskDataSceneResults(resultPayload)
    : getAskDataSceneResults(nestedData);
  const tables: Array<{ title: string; columns: any[]; rows: Record<string, unknown>[]; truncated?: boolean }> = [];

  const addTable = (title: string, rawColumns: any[], rawRows: any[], truncated?: boolean) => {
    const rows = Array.isArray(rawRows)
      ? rawRows.filter(row => row && typeof row === 'object' && !Array.isArray(row))
      : [];
    if (!rows.length) return;
    const keys = rawColumns.length
      ? rawColumns
          .map(column =>
            typeof column === 'string' ? column : String(column?.key || column?.dataIndex || column?.name || ''),
          )
          .filter(Boolean)
      : Object.keys(rows[0]);
    const columns = keys.map(key => {
      const source = rawColumns.find(column =>
        typeof column === 'string'
          ? column === key
          : String(column?.key || column?.dataIndex || column?.name || '') === key,
      );
      const label = typeof source === 'object' ? String(source?.name || source?.title || key) : key;
      return { title: label, dataIndex: key, key, ellipsis: true };
    });
    tables.push({ title, columns, rows, truncated });
  };

  const isSeparateCombined =
    String(combined?.mode || '').toLowerCase() === 'separate' ||
    String(combined?.status || '').toLowerCase() === 'separate' ||
    (Array.isArray(combined?.rows) &&
      combined.rows.length > 0 &&
      (!Array.isArray(combined?.columns) || combined.columns.length === 0) &&
      combined.rows.every(
        (row: any) => row && typeof row === 'object' && Array.isArray(row.rows) && 'scene_id' in row,
      ));

  if (combined && !isSeparateCombined && Array.isArray(combined.rows) && combined.rows.length) {
    addTable('查询结果', Array.isArray(combined.columns) ? combined.columns : [], combined.rows);
  } else if (sceneResults.length) {
    sceneResults.forEach((scene: any) => {
      const sceneName = getAskDataSceneName(scene, sceneNameById);
      addTable(
        sceneName ? `查询结果：${sceneName}` : '查询结果',
        Array.isArray(scene?.columns) ? scene.columns : [],
        scene?.rows,
        scene?.truncated,
      );
    });
  } else if (isSeparateCombined && Array.isArray(combined?.rows)) {
    combined.rows.forEach((scene: any) => {
      const sceneName = getAskDataSceneName(scene, sceneNameById);
      addTable(
        sceneName ? `查询结果：${sceneName}` : '查询结果',
        Array.isArray(scene?.columns) ? scene.columns : [],
        scene?.rows,
        scene?.truncated,
      );
    });
  }

  if (!tables.length) {
    return [
      {
        output_type: 'markdown',
        content: '查询已完成，但本次响应中没有可展示的行数据。',
      },
    ];
  }
  const outputs: ExecutionOutput[] = [
    {
      output_type: 'markdown',
      content: '查询结果已返回，最终答复整理中。以下是查询得到的原始结果：',
    },
  ];
  tables.forEach(table => {
    outputs.push({
      output_type: 'markdown',
      content: `### ${table.title}\n共 ${table.rows.length} 行${table.truncated ? '，结果已截断' : ''}`,
    });
    outputs.push({
      output_type: 'table',
      content: { columns: table.columns, rows: table.rows },
    });
  });
  return outputs;
};

const getAskDataCallId = (payload: any): string =>
  String(payload?.call_id || payload?.query_id || 'legacy').replace(/[^a-zA-Z0-9_-]/g, '_');

const getAskDataStageId = (callId: string, stage: unknown): string => `ask-data-${callId}-${String(stage || 'query')}`;

const isAskDataFormattingStep = (step: any): boolean =>
  String(step?.stage || '').toLowerCase() === 'formatting' ||
  String(step?.id || '')
    .toLowerCase()
    .includes('-formatting');

const normalizeAskDataActionInput = (value: unknown): string => {
  if (value && typeof value === 'object') {
    const question = (value as Record<string, unknown>).question;
    if (typeof question === 'string') return question.trim().replace(/\s+/g, ' ');
  }
  if (typeof value !== 'string') return '';
  try {
    const parsed = JSON.parse(value);
    if (parsed && typeof parsed.question === 'string') return parsed.question.trim().replace(/\s+/g, ' ');
  } catch {
    return value.trim().replace(/\s+/g, ' ');
  }
  return value.trim().replace(/\s+/g, ' ');
};

const collapseDuplicateAskDataSteps = (rawSteps: any[]): any[] => {
  const seenQuestions = new Set<string>();
  return (Array.isArray(rawSteps) ? rawSteps : []).filter(step => {
    if (String(step?.action || '').toLowerCase() !== 'ask_data_query') return true;
    const question = normalizeAskDataActionInput(step?.action_input ?? step?.actionInput);
    if (step?.ask_data_reused || (question && seenQuestions.has(question))) return false;
    if (question) seenQuestions.add(question);
    return true;
  });
};

const buildAskDataFallbackSteps = (resultPayload: any, sceneNameById: AskDataSceneNameLookup = {}): any[] => {
  const scenes = getAskDataSceneResults(resultPayload);
  if (!scenes.length) return [];

  const callId = getAskDataCallId(resultPayload);
  const payloadSceneNameById = buildAskDataSceneNameLookup(resultPayload, sceneNameById);
  const sceneNames = scenes.map((scene: any) => getAskDataSceneName(scene, payloadSceneNameById));
  return [
    {
      id: getAskDataStageId(callId, 'routing'),
      title: '业务场景语义选择完成',
      detail: `已选择场景：${sceneNames.join('、')}`,
      action: 'ask_data_stage',
      status: 'done',
      askDataCallId: callId,
      parentId: `ask-data-${callId}`,
      outputs: buildAskDataStageOutput(
        {
          stage: 'routing',
          title: '业务场景语义选择完成',
          detail: `已选择场景：${sceneNames.join('、')}`,
          status: resultPayload.status,
          resultPayload,
        },
        payloadSceneNameById,
      ),
    },
    {
      id: getAskDataStageId(callId, 'planning'),
      title: '已选中业务场景',
      detail: sceneNames.join('、'),
      action: 'ask_data_stage',
      status: 'done',
      askDataCallId: callId,
      parentId: `ask-data-${callId}`,
      outputs: buildAskDataStageOutput(
        {
          stage: 'planning',
          title: '已选中业务场景',
          detail: sceneNames.join('、'),
          status: resultPayload.status,
          resultPayload,
        },
        payloadSceneNameById,
      ),
    },
    ...scenes.flatMap((scene: any) => {
      const sceneId = getAskDataSceneId(scene) || 'unknown';
      const sceneName = getAskDataSceneName(scene, payloadSceneNameById);
      const status = String(scene?.status || resultPayload.status || '').toLowerCase();
      const failed = status === 'failed' || status === 'error';
      return [
        {
          id: getAskDataStageId(callId, `subagent-${sceneId}`),
          title: `场景子 Agent：${sceneName}`,
          detail: '读取数据字典和业务语义文档',
          action: 'ask_data_stage',
          status: failed ? 'failed' : 'done',
          askDataCallId: callId,
          parentId: `ask-data-${callId}`,
          outputs: buildAskDataStageOutput(
            {
              stage: `subagent-${sceneId}`,
              title: `场景子 Agent：${sceneName}`,
              detail: '读取数据字典和业务语义文档',
              status: failed ? 'failed' : 'done',
              scene,
              resultPayload,
            },
            payloadSceneNameById,
          ),
        },
        {
          id: getAskDataStageId(callId, `sql-gen-${sceneId}`),
          title: `${failed ? 'SQL 生成失败' : 'SQL 生成成功'}：${sceneName}`,
          detail: failed
            ? extractErrorText(scene?.error) || textValue(scene?.message) || '查询失败'
            : '已通过绑定表/视图校验',
          action: 'ask_data_stage',
          status: failed ? 'failed' : 'done',
          askDataCallId: callId,
          parentId: `ask-data-${callId}`,
          outputs: buildAskDataStageOutput(
            {
              stage: `sql-gen-${sceneId}`,
              title: `${failed ? 'SQL 生成失败' : 'SQL 生成成功'}：${sceneName}`,
              detail: failed
                ? extractErrorText(scene?.error) || textValue(scene?.message) || '查询失败'
                : '已通过绑定表/视图校验',
              status: failed ? 'failed' : 'done',
              scene,
              resultPayload,
            },
            payloadSceneNameById,
          ),
        },
      ];
    }),
    {
      id: getAskDataStageId(callId, 'querying'),
      title: '场景 SQL 执行完成',
      detail: `已执行 ${scenes.length} 个场景`,
      action: 'ask_data_stage',
      status: 'done',
      askDataCallId: callId,
      parentId: `ask-data-${callId}`,
      outputs: buildAskDataStageOutput(
        {
          stage: 'querying',
          title: '场景 SQL 执行完成',
          detail: `已执行 ${scenes.length} 个场景`,
          status: resultPayload.status,
          resultPayload,
        },
        payloadSceneNameById,
      ),
    },
    ...scenes.map((scene: any) => {
      const sceneId = getAskDataSceneId(scene) || 'unknown';
      const sceneName = getAskDataSceneName(scene, payloadSceneNameById);
      const status = String(scene?.status || resultPayload.status || '').toLowerCase();
      const failed = status === 'failed' || status === 'error';
      const detail = failed
        ? extractErrorText(scene?.error) || textValue(scene?.message) || '查询失败'
        : `${scene?.row_count ?? 0} 行`;
      return {
        id: getAskDataStageId(callId, `sql-exec-${sceneId}`),
        title: `${failed ? 'SQL 执行失败' : 'SQL 执行成功'}：${sceneName}`,
        detail,
        action: 'ask_data_stage',
        status: failed ? 'failed' : 'done',
        askDataCallId: callId,
        parentId: `ask-data-${callId}`,
        outputs: buildAskDataStageOutput(
          {
            stage: `sql-exec-${sceneId}`,
            title: `${failed ? 'SQL 执行失败' : 'SQL 执行成功'}：${sceneName}`,
            detail,
            status: failed ? 'failed' : 'done',
            scene,
            resultPayload,
          },
          payloadSceneNameById,
        ),
      };
    }),
  ];
};

const normalizeAskDataStepRecord = (step: any, sceneNameById: AskDataSceneNameLookup = {}) => {
  const stageSceneId = getAskDataStageSceneId(step?.id, step?.title, step?.detail);
  const shouldNormalize = isAskDataStageStep(step) || hasAskDataSceneReference(step?.id, step?.title, step?.detail);
  if (!shouldNormalize) return step;
  return {
    ...step,
    title: normalizeAskDataVisibleText(step?.title, sceneNameById, stageSceneId) || step?.title,
    detail: normalizeAskDataVisibleText(step?.detail, sceneNameById, stageSceneId) || step?.detail,
    outputs: Array.isArray(step?.outputs)
      ? step.outputs.map((output: ExecutionOutput) => ({
          ...output,
          content: normalizeAskDataOutputContent(output.content, sceneNameById),
        }))
      : step?.outputs,
  };
};

const mergeAskDataFallbackSteps = (
  rawSteps: any[],
  resultPayload: any,
  sceneNameById: AskDataSceneNameLookup = {},
): any[] => {
  const safeRawSteps = Array.isArray(rawSteps) ? rawSteps : [];
  const payloadSceneNameById = buildAskDataSceneNameLookup(resultPayload, sceneNameById);
  const callId = getAskDataCallId(resultPayload);
  if (
    safeRawSteps.some(
      step =>
        (step.askDataCallId || step.ask_data_call_id) === callId &&
        typeof step.stage === 'string' &&
        step.stage.length > 0,
    )
  ) {
    let structuredSteps = safeRawSteps.filter(step => !isAskDataFormattingStep(step));
    const structuredCallIds = Array.from(
      new Set(
        structuredSteps
          .filter(step => typeof step.stage === 'string' && step.stage.length > 0)
          .map(step => String(step.askDataCallId || step.ask_data_call_id || ''))
          .filter(Boolean),
      ),
    );
    structuredCallIds.forEach(structuredCallId => {
      const operationIndex = structuredSteps.findIndex(
        step =>
          String(step.action || '').toLowerCase() === 'ask_data_query' &&
          String(step.askDataCallId || step.ask_data_call_id || '') === structuredCallId,
      );
      const stageNodes = structuredSteps.filter(
        step =>
          (step.askDataCallId || step.ask_data_call_id) === structuredCallId &&
          typeof step.stage === 'string' &&
          step.stage.length > 0,
      );
      if (operationIndex < 0 || !stageNodes.length) return;
      const firstStageIndex = Math.min(...stageNodes.map(step => structuredSteps.indexOf(step)));
      if (operationIndex < firstStageIndex) return;
      const operation = structuredSteps[operationIndex];
      const groupedSteps = new Set([operation, ...stageNodes]);
      const insertIndex = structuredSteps.slice(0, firstStageIndex).filter(step => !groupedSteps.has(step)).length;
      structuredSteps = structuredSteps.filter(step => !groupedSteps.has(step));
      structuredSteps.splice(insertIndex, 0, operation, ...stageNodes);
    });
    const resultScenes = getAskDataSceneResults(resultPayload);
    const resultRowCount = resultScenes.reduce(
      (total: number, scene: any) => total + (Number(scene?.row_count) || 0),
      0,
    );
    return structuredSteps.map((step, idx) => {
      const normalizedStep = normalizeAskDataStepRecord({ ...step, step: idx + 1 }, payloadSceneNameById);
      if (
        step.stage === 'query' &&
        String(step.askDataCallId || step.ask_data_call_id || '') === callId &&
        ['succeeded', 'partial_succeeded'].includes(String(resultPayload.status || '').toLowerCase())
      ) {
        return {
          ...normalizedStep,
          title: String(resultPayload.status || '').toLowerCase() === 'partial_succeeded' ? '查询部分成功' : '查询成功',
          detail: `返回 ${resultScenes.length} 个场景、${resultRowCount} 行结果`,
          status: 'done',
        };
      }
      return normalizedStep;
    });
  }
  const fallbackSteps = buildAskDataFallbackSteps(resultPayload, payloadSceneNameById);
  if (!fallbackSteps.length) {
    return safeRawSteps.map((step, idx) =>
      normalizeAskDataStepRecord({ ...step, step: idx + 1 }, payloadSceneNameById),
    );
  }

  const rawById = new Map(safeRawSteps.map(step => [String(step?.id || ''), step]));
  const fallbackIds = new Set(fallbackSteps.map(step => step.id));
  const mergedFallbackSteps = fallbackSteps.map(step => {
    const raw = rawById.get(step.id) || {};
    return normalizeAskDataStepRecord(
      {
        ...step,
        ...raw,
        id: step.id,
        outputs: Array.isArray(raw.outputs) && raw.outputs.length ? raw.outputs : step.outputs,
      },
      payloadSceneNameById,
    );
  });
  const rawWithoutFallback = safeRawSteps.filter(step => !fallbackIds.has(String(step?.id || '')));
  const askDataStepIndex = rawWithoutFallback.findIndex(
    step =>
      String(step?.action || '').toLowerCase() === 'ask_data_query' &&
      (!step?.ask_data_call_id || String(step.ask_data_call_id) === callId),
  );
  if (askDataStepIndex < 0) {
    return [...rawWithoutFallback, ...mergedFallbackSteps].map((step, idx) =>
      normalizeAskDataStepRecord({ ...step, step: idx + 1 }, payloadSceneNameById),
    );
  }
  const askDataStep = rawWithoutFallback[askDataStepIndex];
  return [
    ...rawWithoutFallback.slice(0, askDataStepIndex),
    askDataStep,
    ...mergedFallbackSteps,
    ...rawWithoutFallback.slice(askDataStepIndex + 1),
  ].map((step, idx) => normalizeAskDataStepRecord({ ...step, step: idx + 1 }, payloadSceneNameById));
};

const extractAskDataResultPayloadFromSteps = (rawSteps: any[]): any | null => {
  if (!Array.isArray(rawSteps)) return null;
  const askDataStepIndex = rawSteps.findIndex(step => String(step?.action || '').toLowerCase() === 'ask_data_query');
  if (askDataStepIndex < 0) return null;

  const askDataStep = rawSteps[askDataStepIndex];
  const outputTexts = Array.isArray(askDataStep?.outputs)
    ? askDataStep.outputs.map((item: any) => item?.content).filter((item: unknown) => typeof item === 'string')
    : [];

  for (const text of outputTexts) {
    try {
      const parsed = JSON.parse(text as string);
      if (parsed && typeof parsed === 'object' && (Array.isArray(parsed.scenes) || parsed.status || parsed.query_id)) {
        return parsed;
      }
    } catch {
      /* ignore non-json tool output */
    }
  }
  return null;
};

const expandAskDataHistorySteps = (rawSteps: any[], sceneNameById: AskDataSceneNameLookup = {}): any[] => {
  const collapsedSteps = collapseDuplicateAskDataSteps(rawSteps);
  const resultPayload = extractAskDataResultPayloadFromSteps(collapsedSteps);
  return resultPayload ? mergeAskDataFallbackSteps(collapsedSteps, resultPayload, sceneNameById) : collapsedSteps;
};

const _formatFileSize = (bytes: number): string => {
  if (bytes < 1024) return bytes + ' B';
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(2) + ' KB';
  return (bytes / (1024 * 1024)).toFixed(2) + ' MB';
};

const _getFileTypeLabel = (fileName: string, mimeType?: string): string => {
  const ext = fileName.toLowerCase().split('.').pop() || '';
  if (['xlsx', 'xls'].includes(ext) || mimeType?.includes('spreadsheet') || mimeType?.includes('excel')) {
    return '电子表格';
  }
  if (ext === 'csv' || mimeType?.includes('csv')) {
    return '电子表格';
  }
  if (ext === 'pdf' || mimeType?.includes('pdf')) return 'PDF';
  if (['png', 'jpg', 'jpeg', 'gif', 'webp', 'svg'].includes(ext) || mimeType?.includes('image')) return '图片';
  if (['doc', 'docx'].includes(ext) || mimeType?.includes('word')) return 'Word 文档';
  if (['txt', 'md'].includes(ext) || mimeType?.includes('text')) return '文本文件';
  if (['json'].includes(ext)) return 'JSON';
  return '文件';
};

const _getFileIcon = (fileName: string, mimeType?: string) => {
  const ext = fileName.toLowerCase().split('.').pop() || '';
  if (
    ['xlsx', 'xls', 'csv'].includes(ext) ||
    mimeType?.includes('spreadsheet') ||
    mimeType?.includes('excel') ||
    mimeType?.includes('csv')
  ) {
    return <FileExcelOutlined className='text-green-600 text-lg' />;
  }
  if (['png', 'jpg', 'jpeg', 'gif', 'webp', 'svg'].includes(ext) || mimeType?.includes('image')) {
    return <FileImageOutlined className='text-pink-500 text-lg' />;
  }
  if (['ppt', 'pptx'].includes(ext)) {
    return <FilePptOutlined className='text-orange-500 text-lg' />;
  }
  return <FileTextOutlined className='text-blue-500 text-lg' />;
};

// Define file attachment type for user messages
interface FileAttachment {
  name: string;
  size: number;
  type: string;
  attachment_id?: string;
  format?: string;
  parse_status?: string;
  parse_warnings?: string[];
  block_count?: number;
  page_count?: number;
  slide_count?: number;
}

interface UploadedAttachment {
  attachment_id: string;
  filename: string;
  size_bytes: number;
  mime_type?: string | null;
  sha256?: string;
  storage_path: string;
  status?: string;
  format?: string | null;
}

// Define message type for chat
type ReactRunStatus = 'completed' | 'incomplete' | 'failed' | 'cancelled' | 'running';

const normalizeReactRunStatus = (status: unknown): ReactRunStatus | undefined => {
  if (status === 'completed' || status === 'incomplete' || status === 'failed' || status === 'cancelled') {
    return status;
  }
  if (status === 'running') return 'running';
  return undefined;
};

interface ChatMessage {
  id?: string;
  role: 'human' | 'view';
  context: string;
  model_name?: string;
  order?: number;
  thinking?: boolean;
  attachedFile?: FileAttachment;
  attachedFiles?: FileAttachment[];
  attachedKnowledge?: {
    id: number;
    name: string;
    vector_type: string;
    desc?: string;
    owner?: string;
  };
  attachedSkill?: { name: string; id: string };
  attachedScenes?: Array<{ scene_id: string; name: string }>;
  attachedDb?: { db_name: string; db_type: string };
  taskPlan?: TaskItem[];
  attachedConnectors?: AttachedConnector[];
  askDataResult?: AskDataQueryResponse;
  runStatus?: ReactRunStatus;
  terminationReason?: string;
  errorMessage?: string;
}

interface ContextStatus {
  state: 'OK' | 'WARNING' | 'ERROR';
  used_tokens: number;
  max_tokens: number;
  usage_percent: number;
  layer: string | null;
}

const CONTEXT_STATUS_STORAGE_KEY = 'dataman:context-status';
const DEFAULT_CONTEXT_STATUS: ContextStatus = {
  state: 'OK',
  used_tokens: 0,
  max_tokens: 0,
  usage_percent: 0,
  layer: null,
};

function normalizeContextStatus(value: unknown): ContextStatus | null {
  if (!value || typeof value !== 'object') return null;
  const status = value as Partial<ContextStatus>;
  const usedTokens = Number(status.used_tokens);
  const maxTokens = Number(status.max_tokens);
  const usagePercent = Number(status.usage_percent);
  if (!Number.isFinite(usedTokens) || !Number.isFinite(maxTokens) || !Number.isFinite(usagePercent)) return null;
  return {
    state: status.state === 'WARNING' || status.state === 'ERROR' ? status.state : 'OK',
    used_tokens: Math.max(0, usedTokens),
    max_tokens: Math.max(0, maxTokens),
    usage_percent: Math.min(Math.max(usagePercent, 0), 100),
    layer: typeof status.layer === 'string' ? status.layer : null,
  };
}

function getInitialContextStatus(): ContextStatus {
  if (typeof window === 'undefined') return DEFAULT_CONTEXT_STATUS;
  try {
    const stored = window.localStorage.getItem(CONTEXT_STATUS_STORAGE_KEY);
    return normalizeContextStatus(stored ? JSON.parse(stored) : null) || DEFAULT_CONTEXT_STATUS;
  } catch {
    return DEFAULT_CONTEXT_STATUS;
  }
}

function persistContextStatus(status: ContextStatus) {
  if (typeof window === 'undefined') return;
  try {
    window.localStorage.setItem(CONTEXT_STATUS_STORAGE_KEY, JSON.stringify(status));
  } catch {
    /* ignore localStorage failures */
  }
}

const CHAT_DIALOGUE_UPSERT_EVENT = 'dataman:chat-dialogue-upsert';
const CHAT_DIALOGUE_REFRESH_EVENT = 'dataman:chat-dialogue-refresh';
const CHAT_NEW_TASK_EVENT = 'dataman:chat-new-task';

function notifyChatDialogueUpsert(convUid: string, userInput: string) {
  if (typeof window === 'undefined') return;
  window.dispatchEvent(
    new CustomEvent(CHAT_DIALOGUE_UPSERT_EVENT, {
      detail: {
        conv_uid: convUid,
        user_input: userInput,
        user_name: '',
        chat_mode: 'chat_react_agent',
        select_param: '',
        app_code: 'chat_react_agent',
      },
    }),
  );
}

function notifyChatDialogueRefresh() {
  if (typeof window === 'undefined') return;
  window.dispatchEvent(new CustomEvent(CHAT_DIALOGUE_REFRESH_EVENT));
}

function getAskDataStageAction(): string {
  return 'ask_data_stage';
}

interface ExecutionStep {
  id: string;
  step: number;
  title?: string;
  detail: string;
  status: 'running' | 'done' | 'failed' | 'cancelled';
  action?: string;
  confirmationStatus?: 'confirmed';
  actionInput?: string;
  errorType?: string;
  errorMessage?: string;
  retryResolved?: boolean;
  askDataCallId?: string;
  askDataReused?: boolean;
  parentId?: string;
  stage?: string;
  scope?: string;
  taskId?: string;
  startedAt?: string;
  endedAt?: string;
  durationMs?: number;
  result?: Record<string, any> | null;
  error?: Record<string, any> | null;
  scene?: Record<string, any> | null;
  todoMeta?: {
    state?: 'init' | 'progress' | 'done';
    done?: number;
    total?: number;
  };
}

interface ExecutionOutput {
  output_type: string;
  content: any;
}

interface ActiveRun {
  controller: AbortController;
  reader: ReadableStreamDefaultReader<Uint8Array> | null;
  convUid: string;
  responseId: string;
  runId: string;
  cancelled: boolean;
  pendingQuestionRequestId?: string | null;
  taskPlanVersion?: { planId: string; revision: number; sequence: number };
  seenTaskPlanIds: Set<string>;
  terminatedStepIds: Set<string>;
  bufferedEvents: any[];
  processPayload?: (payload: any) => void;
  completed?: boolean;
}

interface ConversationSurfaceSnapshot {
  messages: ChatMessage[];
  executionMap: Record<string, any>;
  artifacts: Artifact[];
  taskPlan: TaskItem[];
  pendingQuestion: PlaygroundPendingQuestion | null;
  streamingSummary: string;
  summaryComplete: boolean;
  activeMessageId: string | null;
  activeViewMsgId: string | null;
  rightPanelTab: RightPanelTab;
  rightPanelView: PanelView;
  selectedStepId: string | null;
  previewArtifact: Artifact | null;
  chartPreview: ChartPreview | null;
  dataAnalysis: ColumnAnalysis[] | null;
  createdSkillNames: Record<string, string>;
  filePreview: FilePreview | null;
  filePreviewError: string | null;
  uploadedFilePath: string | null;
  contextStatus: ContextStatus;
}

interface PlaygroundPendingQuestion {
  request_id: string;
  conv_id: string;
  questions: Array<{
    question: string;
    header?: string;
    options?: Array<{ label: string; description?: string }>;
    multiple?: boolean;
    custom?: boolean;
  }>;
}

const getTodoProgressMeta = (tasks: TaskItem[]): NonNullable<ExecutionStep['todoMeta']> => {
  const total = tasks.length;
  const done = tasks.filter(task => task.status === 'completed').length;
  return {
    state: total > 0 && done === total ? 'done' : done === 0 ? 'init' : 'progress',
    done,
    total,
  };
};

const CANCELLED_RESPONSE_TEXT = '任务已取消。';

const cancelTaskItems = (tasks?: TaskItem[]): TaskItem[] =>
  (tasks || []).map(task =>
    task.status === 'pending' || task.status === 'in_progress' ? { ...task, status: 'cancelled' } : task,
  );

interface FilePreview {
  kind: 'table' | 'text';
  file_name?: string;
  file_path?: string;
  columns?: string[];
  rows?: Record<string, any>[];
  text?: string;
  shape?: [number, number];
}

interface ChartPreview {
  chartType?: ChartType;
  data: Array<{ x: string | number; y: number; [key: string]: any }>;
  xField: string;
  yField: string;
  seriesField?: string;
  colorField?: string;
  angleField?: string;
  title?: string;
  description?: string;
  smooth?: boolean;
}

interface Skill {
  id: string;
  name: string;
  description: string;
  type: 'official' | 'personal';
  icon?: string;
}

type ArtifactType = 'file' | 'table' | 'chart' | 'image' | 'code' | 'markdown' | 'summary' | 'html';

interface Artifact {
  id: string;
  type: ArtifactType;
  name: string;
  content: any;
  createdAt: number;
  messageId?: string;
  stepId?: string;
  downloadable?: boolean;
  mimeType?: string;
  size?: number;
  filePath?: string;
  rowCount?: number;
  columnCount?: number;
  sceneName?: string;
  truncated?: boolean;
  // Chart-specific metadata
  chartType?: ChartType;
  chartConfig?: Partial<ChartConfig>;
}

type RightPanelTab = 'preview' | 'files' | 'charts' | 'tables' | 'analysis' | 'preprocess' | 'summary';

const _convertExecutionToMessageParts = (
  execution:
    | {
        steps: ExecutionStep[];
        outputs: Record<string, ExecutionOutput[]>;
        activeStepId: string | null;
        collapsed: boolean;
      }
    | undefined,
): MessagePart[] => {
  if (!execution || !execution.steps.length) return [];

  return execution.steps.map((step): ToolPart => {
    const outputs = execution.outputs[step.id] || [];
    const outputText = outputs
      .map(o => {
        if (o.output_type === 'text' || o.output_type === 'markdown') {
          return String(o.content);
        }
        if (o.output_type === 'code') {
          return `\`\`\`\n${String(o.content)}\n\`\`\``;
        }
        if (o.output_type === 'table' || o.output_type === 'json') {
          return JSON.stringify(o.content, null, 2);
        }
        if (o.output_type === 'html') {
          return '[HTML Report]';
        }
        return String(o.content);
      })
      .filter(Boolean)
      .join('\n');

    const statusMap: Record<string, ToolStatus> = {
      running: 'running',
      done: 'completed',
      failed: 'error',
      cancelled: 'error',
    };

    const actionLower = (step.action || '').toLowerCase();
    const isSkill =
      actionLower.includes('skill') ||
      actionLower === 'execute_skill_script_file' ||
      actionLower === 'get_skill_resource' ||
      actionLower === 'select_skill' ||
      actionLower === 'load_skill';
    const toolName = isSkill
      ? 'skill'
      : step.title?.toLowerCase().includes('skill')
        ? 'skill'
        : step.title?.toLowerCase().includes('read')
          ? 'read'
          : step.title?.toLowerCase().includes('write')
            ? 'write'
            : step.title?.toLowerCase().includes('code') ||
                step.title?.toLowerCase().includes('execute') ||
                actionLower === 'shell_interpreter'
              ? 'bash'
              : 'task';

    return {
      id: step.id,
      type: 'tool',
      tool: toolName,
      state: {
        status: statusMap[step.status] || 'pending',
        input: { description: step.title || 'Step', detail: step.detail },
        output: outputText || step.errorMessage || step.detail,
      },
    };
  });
};

// Convert execution data to Manus panel format
const convertToManusFormat = (
  execution:
    | {
        steps: ExecutionStep[];
        outputs: Record<string, ExecutionOutput[]>;
        activeStepId: string | null;
        collapsed: boolean;
        stepThoughts?: Record<string, string>;
      }
    | undefined,
  _userQuery?: string,
  t?: (key: string) => string,
  sceneNameById: AskDataSceneNameLookup = {},
): {
  sections: ThinkingSection[];
  activeStep: ActiveStepInfo | null;
  outputs: ManusExecutionOutput[];
  stepThoughts: Record<string, string>;
} => {
  if (!execution || !execution.steps.length) {
    return { sections: [], activeStep: null, outputs: [], stepThoughts: execution?.stepThoughts || {} };
  }

  // Determine step type from title
  const getStepType = (title?: string, action?: string): StepType => {
    // Check action name first — it's the most reliable indicator
    const actionLower = (action || '').toLowerCase();
    if (
      actionLower.includes('skill') ||
      actionLower === 'execute_skill_script_file' ||
      actionLower === 'get_skill_resource' ||
      actionLower === 'select_skill' ||
      actionLower === 'load_skill'
    )
      return 'skill';
    if (actionLower === 'code_interpreter' || actionLower === 'execute_analysis') return 'python';
    if (actionLower === 'shell_interpreter') return 'bash';
    if (actionLower === 'ask_data_stage') return 'task';
    if (actionLower === 'react_thinking') return 'task';
    if (actionLower === 'final_response') return 'task';
    if (actionLower === 'final_response_thought') return 'task';
    if (actionLower === 'html_interpreter') return 'html';
    if (actionLower === 'question') return 'question';

    const lower = (title || '').toLowerCase();
    if (
      lower.includes('load_skill') ||
      lower.includes('load skill') ||
      lower.includes('execute_skill_script_file') ||
      lower.includes('get_skill_resource') ||
      lower.includes('select_skill')
    )
      return 'skill';
    if (lower.includes('read') || lower.includes('load')) return 'read';
    if (lower.includes('edit')) return 'edit';
    if (lower.includes('write') || lower.includes('save')) return 'write';
    if (lower.includes('bash') || lower.includes('execute') || lower.includes('command') || lower.includes('shell'))
      return 'bash';
    if (lower.includes('grep') || lower.includes('search')) return 'grep';
    if (lower.includes('glob') || lower.includes('find')) return 'glob';
    if (lower.includes('html')) return 'html';
    if (lower.includes('python') || lower.includes('code')) return 'python';
    if (lower.includes('question')) return 'question';
    if (lower.includes('skill')) return 'skill';
    if (lower.includes('task')) return 'task';
    return 'other';
  };

  // Get step status mapping
  const getStepStatus = (status: string): 'pending' | 'running' | 'completed' | 'error' | 'cancelled' => {
    if (status === 'running') return 'running';
    if (status === 'done' || status === 'completed') return 'completed';
    if (status === 'failed' || status === 'error') return 'error';
    if (status === 'cancelled') return 'cancelled';
    return 'pending';
  };

  const isCompletedThinkingPlaceholder = (step: ExecutionStep) => {
    if (step.status === 'running') return false;
    const actionLower = String(step.action || '')
      .trim()
      .toLowerCase();
    if (actionLower === 'react_thinking') return true;
    const title = (step.title || '')
      .trim()
      .toLowerCase()
      .replace(/\.{3}$/, '');
    return title === 'thinking' || title === '思考中' || title === '正在思考中';
  };

  const hasAskDataInTurn = execution.steps.some(candidate => {
    const a = String(candidate.action || '').toLowerCase();
    return a === 'ask_data_query' || a === 'ask_data_stage' || Boolean(candidate.askDataCallId);
  });

  const resolveCodeStepPresentation = (
    rawStep: ExecutionStep,
    displayStep: ExecutionStep,
    mappedStatus: 'pending' | 'running' | 'completed' | 'error' | 'cancelled',
    cleanDetail?: string,
  ): { title: string; detail?: string; badgeLabel?: string } | null => {
    const actionLower = String(displayStep.action || '').toLowerCase();
    const rawTitleLower = String(displayStep.title || '')
      .trim()
      .toLowerCase();
    const isCodeStep =
      actionLower === 'code_interpreter' ||
      actionLower === 'execute_analysis' ||
      rawTitleLower === 'code_interpreter' ||
      rawTitleLower === 'execute_analysis';
    if (!isCodeStep) return null;

    const stepOutputs = execution.outputs[rawStep.id] || [];
    let codeText = '';
    if (displayStep.actionInput) {
      if (typeof displayStep.actionInput === 'string') {
        try {
          const parsed = JSON.parse(displayStep.actionInput);
          codeText = typeof parsed?.code === 'string' ? parsed.code : displayStep.actionInput;
        } catch {
          codeText = displayStep.actionInput;
        }
      } else if (typeof displayStep.actionInput?.code === 'string') {
        codeText = displayStep.actionInput.code;
      }
    }
    if (!codeText) {
      const codeOutput = stepOutputs.find(o => o.output_type === 'code');
      if (codeOutput && typeof codeOutput.content === 'string') {
        codeText = codeOutput.content;
      }
    }

    const hasImageOutput = stepOutputs.some(o => o.output_type === 'image');
    const isChartStep = hasImageOutput || /\b(?:matplotlib|pyplot|seaborn|plotly|savefig|plt\.)\b/i.test(codeText);
    const isAskDataMetricStep =
      !isChartStep && (hasAskDataInTurn || /(?:ASK_DATA_FILES|LATEST_ASK_DATA_FILE|ask_data_)/i.test(codeText));

    const isPlaceholderDetail =
      !cleanDetail ||
      cleanDetail === 'Thought/Action/Observation' ||
      /^Action:\s*(?:code_interpreter|execute_analysis)$/i.test(cleanDetail);

    if (isChartStep) {
      return {
        badgeLabel: '图表绘制',
        title:
          mappedStatus === 'running' || mappedStatus === 'pending'
            ? '图表生成中'
            : mappedStatus === 'error'
              ? '图表生成失败'
              : mappedStatus === 'cancelled'
                ? '图表生成已取消'
                : '图表生成完成',
        detail: isPlaceholderDetail
          ? mappedStatus === 'running' || mappedStatus === 'pending'
            ? '正在根据数据绘制可视化图表'
            : mappedStatus === 'error'
              ? '点击节点查看图表生成错误详情'
              : mappedStatus === 'cancelled'
                ? '图表生成已取消'
                : '点击节点查看脚本与生成图表'
          : cleanDetail,
      };
    }

    if (isAskDataMetricStep) {
      return {
        badgeLabel: '数据分析',
        title:
          mappedStatus === 'running' || mappedStatus === 'pending'
            ? '指标计算中'
            : mappedStatus === 'error'
              ? '指标计算失败'
              : mappedStatus === 'cancelled'
                ? '指标计算已取消'
                : '指标计算完成',
        detail: isPlaceholderDetail
          ? mappedStatus === 'running' || mappedStatus === 'pending'
            ? '正在基于查询数据执行统计与指标计算'
            : mappedStatus === 'error'
              ? '点击节点查看计算错误详情'
              : mappedStatus === 'cancelled'
                ? '指标计算已取消'
                : '点击节点查看计算过程与指标结果'
          : cleanDetail,
      };
    }

    return {
      title:
        mappedStatus === 'running' || mappedStatus === 'pending'
          ? '代码执行中'
          : mappedStatus === 'error'
            ? '代码执行失败'
            : mappedStatus === 'cancelled'
              ? '代码执行已取消'
              : '代码执行完成',
      detail: isPlaceholderDetail
        ? mappedStatus === 'running' || mappedStatus === 'pending'
          ? '正在运行 Python 脚本'
          : mappedStatus === 'error'
            ? '点击节点查看执行错误详情'
            : mappedStatus === 'cancelled'
              ? '代码执行已取消'
              : '点击节点查看代码与执行结果'
        : cleanDetail,
    };
  };

  const resolveStepPresentation = (
    raw: ExecutionStep,
    disp: ExecutionStep,
    st: 'pending' | 'running' | 'completed' | 'error' | 'cancelled',
    detailText?: string,
  ): { title: string; detail?: string; badgeLabel?: string } | null => {
    const codePres = resolveCodeStepPresentation(raw, disp, st, detailText);
    if (codePres) return codePres;
    const act = String(disp.action || '').toLowerCase();
    if (act === 'react_thinking') {
      return {
        badgeLabel: '任务规划',
        title: disp.title || '正在规划下一步',
        detail: detailText || '正在分析任务并决定下一步操作',
      };
    }
    if (act === 'final_response') {
      const isPlaceholder = !detailText || detailText.toLowerCase() === 'final response';
      return {
        badgeLabel: '最终回复',
        title:
          st === 'running' || st === 'pending'
            ? '正在生成最终回复'
            : st === 'error'
              ? '最终回复失败'
              : st === 'cancelled'
                ? '最终回复已取消'
                : '最终回复',
        detail: isPlaceholder
          ? st === 'running' || st === 'pending'
            ? '正在结合数据与口径整理回答'
            : st === 'error'
              ? '最终回复生成失败'
              : st === 'cancelled'
                ? '最终回复已取消'
                : '已生成最终回答'
          : detailText,
      };
    }
    if (act === 'html_interpreter') {
      const isPlaceholder =
        !detailText || detailText === 'Thought/Action/Observation' || /^Action:\s*html_interpreter$/i.test(detailText);
      return {
        badgeLabel: '报告生成',
        title:
          st === 'running' || st === 'pending'
            ? '报告页面生成中'
            : st === 'error'
              ? '报告页面生成失败'
              : st === 'cancelled'
                ? '报告页面生成已取消'
                : '报告页面生成完成',
        detail: isPlaceholder
          ? st === 'running' || st === 'pending'
            ? '正在构建可视化分析报告页面'
            : st === 'error'
              ? '点击节点查看错误详情'
              : st === 'cancelled'
                ? '报告页面生成已取消'
                : '点击节点预览生成的报告页面'
          : detailText,
      };
    }
    if (act === 'load_skill' && String(disp.title || '').toLowerCase() === 'load_skill') {
      const isPlaceholder = !detailText || detailText === 'Thought/Action/Observation';
      return {
        badgeLabel: '加载技能',
        title: st === 'running' || st === 'pending' ? '正在加载技能' : st === 'error' ? '技能加载失败' : '技能加载完成',
        detail: isPlaceholder
          ? st === 'running' || st === 'pending'
            ? '正在读取技能说明与规范'
            : '已加载技能说明'
          : detailText,
      };
    }
    return null;
  };

  // Group steps into sections (for now, create one section with all steps)
  // In a more advanced version, you could group by phase/category
  const steps: ManusExecutionStep[] = execution.steps
    .filter(step => {
      const action = String(step.action || '').toLowerCase();
      if (action === 'ask_data_query' && step.askDataCallId) {
        const hasQueryStage = execution.steps.some(
          candidate => candidate.stage === 'query' && candidate.askDataCallId === step.askDataCallId,
        );
        if (hasQueryStage) return false;
      }
      const detail = (step.detail || '').toLowerCase();
      return !detail.includes('action: terminate') && !isCompletedThinkingPlaceholder(step);
    })
    .map(step => {
      const displayStep = normalizeAskDataStepRecord(step, sceneNameById);
      const cleanDetail = displayStep.detail?.replace(/^Thought:.*\n?/gm, '').trim();
      const mappedStatus = getStepStatus(step.status);
      const stepPresentation = resolveStepPresentation(step, displayStep, mappedStatus, cleanDetail);
      const finalTitle = stepPresentation?.title || displayStep.title || `Step ${step.step}`;
      const finalDetail = stepPresentation ? stepPresentation.detail : cleanDetail;
      return {
        id: step.id,
        type: getStepType(displayStep.title, displayStep.action),
        title: finalTitle,
        subtitle: finalDetail?.split('\n')[0]?.slice(0, 80),
        description: finalDetail || undefined,
        parentId: displayStep.action === 'final_response' ? undefined : step.parentId,
        action: displayStep.action,
        phase: (displayStep as any).phase,
        badgeLabel: stepPresentation?.badgeLabel,
        status: mappedStatus,
        errorMessage: step.errorMessage,
        retryResolved: step.retryResolved,
        durationMs: step.durationMs,
        startedAt: step.startedAt,
        confirmationStatus: step.confirmationStatus,
      };
    });

  const sections: ThinkingSection[] = steps.length
    ? [
        {
          id: 'section-execution',
          title: t ? t('execution_steps') : 'Execution Steps',
          isCompleted: steps.every(s => s.status === 'completed' || s.status === 'cancelled'),
          steps,
        },
      ]
    : [];

  // Get active step info
  let activeStep: ActiveStepInfo | null = null;
  if (execution.activeStepId) {
    const step = execution.steps.find(s => s.id === execution.activeStepId);
    if (step && !isCompletedThinkingPlaceholder(step)) {
      const displayStep = normalizeAskDataStepRecord(step, sceneNameById);
      const cleanDetail = displayStep.detail?.replace(/^Thought:.*\n?/gm, '').trim();
      const mappedStatus = getStepStatus(step.status);
      const activePresentation = resolveStepPresentation(step, displayStep, mappedStatus, cleanDetail);
      const activeTitle = activePresentation?.title || displayStep.title || `Step ${step.step}`;
      const activeDetail = activePresentation ? activePresentation.detail : cleanDetail;
      activeStep = {
        id: step.id,
        type: getStepType(displayStep.title, displayStep.action),
        title: activeTitle,
        subtitle: activeDetail?.split('\n')[0]?.slice(0, 80),
        status: mappedStatus,
        detail: activeDetail,
        action: displayStep.action,
        actionInput: displayStep.actionInput,
      };
    }
  }

  // Get outputs for active step
  const selectedStep = execution.activeStepId ? execution.steps.find(s => s.id === execution.activeStepId) : undefined;
  const normalizeActiveOutputs = isAskDataStageStep(selectedStep);
  const outputs: ManusExecutionOutput[] = execution.activeStepId
    ? (execution.outputs[execution.activeStepId] || []).map(o => ({
        output_type: o.output_type as any,
        content: normalizeActiveOutputs ? normalizeAskDataOutputContent(o.content, sceneNameById) : o.content,
        timestamp: Date.now(),
      }))
    : [];

  return { sections, activeStep, outputs, stepThoughts: execution?.stepThoughts || {} };
};

const Playground: NextPage = () => {
  const router = useRouter();
  const runManager = useReactRunManager();
  const { t: translate } = useTranslation();
  const t = translate as unknown as (key: string, options?: Record<string, unknown>) => string;
  const { isAuthenticated, model, setModel, resetModelToDefault } = useContext(ChatContext);
  const interfaceStyle = useInterfaceStyle();
  const [query, setQuery] = useState('');
  const [loading, setLoading] = useState(false);
  const [askDataSceneNameById, setAskDataSceneNameById] = useState<AskDataSceneNameLookup>({});
  const askDataSceneNameByIdRef = useRef<AskDataSceneNameLookup>({});
  const [availableScenes, setAvailableScenes] = useState<Capability[]>([]);
  const [availableScenesLoading, setAvailableScenesLoading] = useState(false);
  const [selectedScenes, setSelectedScenes] = useState<Capability[]>([]);
  const [isSceneDrawerOpen, setIsSceneDrawerOpen] = useState(false);
  const heroInputRef = useRef<any>(null);
  const chatInputRef = useRef<any>(null);

  useEffect(() => {
    askDataSceneNameByIdRef.current = askDataSceneNameById;
  }, [askDataSceneNameById]);

  const refreshAvailableScenes = useCallback(
    async (options?: { silent?: boolean }) => {
      if (!isAuthenticated) {
        setAvailableScenes([]);
        setSelectedScenes([]);
        return;
      }
      if (!options?.silent) setAvailableScenesLoading(true);
      try {
        const response = await listCapabilities();
        const items = response.data?.items ?? [];
        setAvailableScenes(items);
        const capabilityLookup: AskDataSceneNameLookup = {};
        const byId = new Map<string, Capability>();
        items.forEach(item => {
          if (item.scene_id) {
            byId.set(item.scene_id, item);
            if (item.name) capabilityLookup[item.scene_id] = item.name;
          }
        });
        if (Object.keys(capabilityLookup).length > 0) {
          setAskDataSceneNameById(prev => ({ ...prev, ...capabilityLookup }));
        }
        // Reconcile pinned scenes against the caller's latest authorized active list.
        setSelectedScenes(prev => prev.map(item => byId.get(item.scene_id)).filter(Boolean) as Capability[]);
      } catch {
        // Keep current state on transient network error; auth expiry is handled globally.
      } finally {
        if (!options?.silent) setAvailableScenesLoading(false);
      }
    },
    [isAuthenticated],
  );

  useEffect(() => {
    void refreshAvailableScenes();
  }, [refreshAvailableScenes]);

  useEffect(() => {
    if (!isAuthenticated || typeof window === 'undefined') return;
    let lastRefreshAt = Date.now();
    const handleVisibilityOrFocus = () => {
      if (document.visibilityState === 'hidden') return;
      const now = Date.now();
      if (now - lastRefreshAt < 5000) return;
      lastRefreshAt = now;
      void refreshAvailableScenes({ silent: true });
    };
    window.addEventListener('focus', handleVisibilityOrFocus);
    document.addEventListener('visibilitychange', handleVisibilityOrFocus);
    return () => {
      window.removeEventListener('focus', handleVisibilityOrFocus);
      document.removeEventListener('visibilitychange', handleVisibilityOrFocus);
    };
  }, [isAuthenticated, refreshAvailableScenes]);

  useEffect(() => {
    if (!isAuthenticated) return;
    let cancelled = false;
    void (async () => {
      const pageSize = 100;
      let page = 1;
      const nextLookup: AskDataSceneNameLookup = {};

      while (!cancelled) {
        const response = await listScenes({ page, page_size: pageSize });
        const data = response.data;
        const items = data?.items || [];

        items.forEach((scene: SceneSummary) => {
          if (scene.scene_id && scene.name) nextLookup[scene.scene_id] = scene.name;
        });

        if (!data?.total || page * pageSize >= data.total || items.length === 0) break;
        page += 1;
      }

      if (!cancelled) setAskDataSceneNameById(prev => ({ ...prev, ...nextLookup }));
    })().catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [isAuthenticated]);

  const focusActiveInput = useCallback(() => {
    window.requestAnimationFrame(() => {
      const target = chatInputRef.current || heroInputRef.current;
      target?.focus?.();
    });
  }, []);

  const handleToggleScene = useCallback(
    (scene: Capability) => {
      setSelectedScenes(prev => {
        const exists = prev.some(item => item.scene_id === scene.scene_id);
        if (exists) {
          return prev.filter(item => item.scene_id !== scene.scene_id);
        }
        if (prev.length >= MAX_SELECTED_ASK_DATA_SCENES) {
          message.warning(`单次提问最多挂载 ${MAX_SELECTED_ASK_DATA_SCENES} 个查数场景`);
          return prev;
        }
        return [...prev, scene];
      });
      focusActiveInput();
    },
    [focusActiveInput],
  );

  const handleRemoveScene = useCallback((sceneId: string) => {
    setSelectedScenes(prev => prev.filter(item => item.scene_id !== sceneId));
  }, []);

  useEffect(() => {
    const prompt = router.query.q;
    if (typeof prompt === 'string' && prompt.trim()) {
      setQuery(prompt);
    }
  }, [router.query.q]);

  useEffect(() => {
    const sceneParam = router.query.scene_id;
    if (typeof sceneParam !== 'string' || !sceneParam.trim() || availableScenes.length === 0) return;
    const matched = availableScenes.find(item => item.scene_id === sceneParam.trim());
    if (!matched) return;
    setSelectedScenes(prev =>
      prev.some(item => item.scene_id === matched.scene_id)
        ? prev
        : [...prev.slice(0, MAX_SELECTED_ASK_DATA_SCENES - 1), matched],
    );
  }, [router.query.scene_id, availableScenes]);

  // Contexts
  const [uploadedFiles, setUploadedFiles] = useState<File[]>([]);
  const uploadedFilesRef = useRef<File[]>([]);

  // Chat messages state
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [conversationId, setConversationId] = useState<string | null>(null);
  const messagesEndRef = useRef<HTMLDivElement>(null);

  const [executionMap, setExecutionMap] = useState<
    Record<
      string,
      {
        steps: ExecutionStep[];
        outputs: Record<string, ExecutionOutput[]>;
        activeStepId: string | null;
        collapsed: boolean;
        stepThoughts: Record<string, string>;
      }
    >
  >({});
  const [activeMessageId, setActiveMessageId] = useState<string | null>(null);
  const [uploadedFilePath, setUploadedFilePath] = useState<string | null>(null);
  const [filePreview, setFilePreview] = useState<FilePreview | null>(null);
  const [_filePreviewLoading, setFilePreviewLoading] = useState(false);
  const [_filePreviewError, setFilePreviewError] = useState<string | null>(null);
  const [chartPreview, setChartPreview] = useState<ChartPreview | null>(null);
  const lastArtifactKeyRef = useRef<string>('');

  const [artifacts, setArtifacts] = useState<Artifact[]>([]);
  const [createdSkillNames, setCreatedSkillNames] = useState<Record<string, string>>({});
  const [_rightPanelTab, setRightPanelTab] = useState<RightPanelTab>('preview');
  const [streamingSummary, setStreamingSummary] = useState<string>('');
  const [_summaryComplete, setSummaryComplete] = useState(false);
  const [_dataAnalysis, setDataAnalysis] = useState<ColumnAnalysis[] | null>(null);
  const [_analysisLoading, setAnalysisLoading] = useState(false);
  const [_showProfessionalReport, _setShowProfessionalReport] = useState(false);
  const [_preprocessedData, _setPreprocessedData] = useState<PreprocessingResult | null>(null);

  const [isSkillPanelOpen, setIsSkillPanelOpen] = useState(false);
  const [selectedSkill, setSelectedSkill] = useState<Skill | null>(null);
  const [skillSearchQuery, setSkillSearchQuery] = useState('');

  const selectedConnectors: ConnectorInstance[] = [];

  // HITL 确认轮询临时关闭：当前不需要写操作前的人工确认能力。
  // 恢复连接器入口时把下一行改回 `loading && selectedConnectors.length > 0` 即可，
  // 后端 _PENDING_CONFIRMATIONS 通道 / ConfirmDialog 组件保持原样未删除。
  const isConfirmPollingActive = false;
  const { pendingConfirmation, approve, deny, dismiss } = useConfirmPolling({
    isActive: isConfirmPollingActive,
  });

  const [selectedStepId, setSelectedStepId] = useState<string | null>(null);
  const [rightPanelCollapsed, setRightPanelCollapsed] = useState(true);
  const [rightPanelView, setRightPanelView] = useState<PanelView>('execution');
  const [rightPanelWidth, setRightPanelWidth] = useState(DEFAULT_RIGHT_PANEL_WIDTH);
  const [rightPanelMaxWidth, setRightPanelMaxWidth] = useState(MAX_RIGHT_PANEL_WIDTH);
  const [isRightPanelResizing, setIsRightPanelResizing] = useState(false);
  const workspaceRef = useRef<HTMLDivElement>(null);
  const rightPanelRef = useRef<HTMLDivElement>(null);
  const rightPanelWidthRef = useRef(DEFAULT_RIGHT_PANEL_WIDTH);
  const resizePointerIdRef = useRef<number | null>(null);
  const selectedStepIdRef = useRef(selectedStepId);
  const rightPanelViewRef = useRef(rightPanelView);
  useEffect(() => {
    selectedStepIdRef.current = selectedStepId;
  }, [selectedStepId]);
  useEffect(() => {
    rightPanelViewRef.current = rightPanelView;
  }, [rightPanelView]);

  useEffect(() => {
    try {
      const storedWidth = Number(window.localStorage.getItem(RIGHT_PANEL_WIDTH_STORAGE_KEY));
      if (
        Number.isFinite(storedWidth) &&
        storedWidth >= MIN_RIGHT_PANEL_WIDTH &&
        storedWidth <= MAX_RIGHT_PANEL_WIDTH
      ) {
        rightPanelWidthRef.current = storedWidth;
        setRightPanelWidth(storedWidth);
      }
    } catch {
      // Keep the default width when browser storage is unavailable.
    }
  }, []);

  useEffect(() => {
    const workspace = workspaceRef.current;
    if (!workspace) return;

    const updateMaxWidth = () => setRightPanelMaxWidth(getAvailableRightPanelWidth(workspace));
    updateMaxWidth();

    if (typeof ResizeObserver === 'undefined') {
      window.addEventListener('resize', updateMaxWidth);
      return () => window.removeEventListener('resize', updateMaxWidth);
    }

    const observer = new ResizeObserver(updateMaxWidth);
    observer.observe(workspace);
    return () => observer.disconnect();
  }, [messages.length]);

  const saveRightPanelWidth = useCallback((width: number) => {
    const boundedWidth = Math.round(Math.max(MIN_RIGHT_PANEL_WIDTH, Math.min(MAX_RIGHT_PANEL_WIDTH, width)));
    rightPanelWidthRef.current = boundedWidth;
    setRightPanelWidth(boundedWidth);
    try {
      window.localStorage.setItem(RIGHT_PANEL_WIDTH_STORAGE_KEY, String(boundedWidth));
    } catch {
      // Resizing remains available when browser storage is unavailable.
    }
  }, []);

  useEffect(() => {
    if (!isRightPanelResizing) return;

    const onPointerMove = (event: PointerEvent) => {
      if (event.pointerId !== resizePointerIdRef.current) return;
      const workspace = workspaceRef.current;
      const panel = rightPanelRef.current;
      if (!workspace || !panel) return;

      const maxWidth = getAvailableRightPanelWidth(workspace);
      const minWidth = Math.min(MIN_RIGHT_PANEL_WIDTH, maxWidth);
      const nextWidth = Math.max(minWidth, Math.min(maxWidth, panel.getBoundingClientRect().right - event.clientX));
      rightPanelWidthRef.current = nextWidth;
      setRightPanelWidth(nextWidth);
    };

    const onPointerEnd = (event: PointerEvent) => {
      if (event.pointerId !== resizePointerIdRef.current) return;
      resizePointerIdRef.current = null;
      saveRightPanelWidth(rightPanelWidthRef.current);
      setIsRightPanelResizing(false);
    };

    window.addEventListener('pointermove', onPointerMove);
    window.addEventListener('pointerup', onPointerEnd);
    window.addEventListener('pointercancel', onPointerEnd);
    return () => {
      window.removeEventListener('pointermove', onPointerMove);
      window.removeEventListener('pointerup', onPointerEnd);
      window.removeEventListener('pointercancel', onPointerEnd);
    };
  }, [isRightPanelResizing, saveRightPanelWidth]);

  const effectiveRightPanelWidth = Math.min(rightPanelWidth, rightPanelMaxWidth);
  const rightPanelWidthStyle = {
    '--dashboard-chat-right-panel-width': `${effectiveRightPanelWidth}px`,
  } as CSSProperties;

  const handlePanelResizeKeyDown = (event: React.KeyboardEvent<HTMLDivElement>) => {
    const workspace = workspaceRef.current;
    if (!workspace) return;

    const maxWidth = getAvailableRightPanelWidth(workspace);
    const minWidth = Math.min(MIN_RIGHT_PANEL_WIDTH, maxWidth);
    const step = event.shiftKey ? 40 : 16;
    let nextWidth: number;

    if (event.key === 'ArrowLeft') nextWidth = effectiveRightPanelWidth + step;
    else if (event.key === 'ArrowRight') nextWidth = effectiveRightPanelWidth - step;
    else if (event.key === 'Home') nextWidth = minWidth;
    else if (event.key === 'End') nextWidth = maxWidth;
    else return;

    event.preventDefault();
    saveRightPanelWidth(Math.max(minWidth, Math.min(maxWidth, nextWidth)));
  };

  const [previewArtifact, setPreviewArtifact] = useState<Artifact | null>(null);

  // Active round tracking: which view message is currently selected for the right panel
  const [activeViewMsgId, setActiveViewMsgId] = useState<string | null>(null);

  // Track step IDs that belong to a terminate action so we can suppress them
  const preloadedFilePathRef = useRef<string | null>(null);
  const historyLoadSeqRef = useRef(0);
  const activeRunRef = useRef<ActiveRun | null>(null);
  const selectedConversationRef = useRef<string | null>(null);
  const currentSurfaceRef = useRef<ConversationSurfaceSnapshot | null>(null);

  const [historyLoading, setHistoryLoading] = useState(false);
  const [contextStatus, setContextStatus] = useState<ContextStatus>(() => getInitialContextStatus());
  const [pendingQuestion, setPendingQuestion] = useState<PlaygroundPendingQuestion | null>(null);
  const [taskPlan, setTaskPlan] = useState<TaskItem[]>([]);

  useEffect(() => {
    selectedConversationRef.current = conversationId;
  }, [conversationId]);

  useEffect(() => {
    const conversationRun = runManager.findByConversation(conversationId);
    activeRunRef.current = conversationRun?.detached ? null : (conversationRun as ActiveRun | null);
    runManager.activateConversation(conversationId);
    setLoading(Boolean(conversationRun));
  }, [conversationId, runManager]);

  currentSurfaceRef.current = {
    messages,
    executionMap,
    artifacts,
    taskPlan,
    pendingQuestion,
    streamingSummary,
    summaryComplete: _summaryComplete,
    activeMessageId,
    activeViewMsgId,
    rightPanelTab: _rightPanelTab,
    rightPanelView,
    selectedStepId,
    previewArtifact,
    chartPreview,
    dataAnalysis: _dataAnalysis,
    createdSkillNames,
    filePreview,
    filePreviewError: _filePreviewError,
    uploadedFilePath,
    contextStatus,
  };

  const cacheCurrentSurface = useCallback(
    (convUid: string | null) => {
      const surface = currentSurfaceRef.current;
      if (convUid && surface) runManager.cacheSurface(convUid, surface);
    },
    [runManager],
  );

  const restoreSurface = useCallback((surface: ConversationSurfaceSnapshot) => {
    setMessages(surface.messages);
    setExecutionMap(surface.executionMap);
    setArtifacts(surface.artifacts);
    setTaskPlan(surface.taskPlan);
    setPendingQuestion(surface.pendingQuestion);
    setStreamingSummary(surface.streamingSummary);
    setSummaryComplete(surface.summaryComplete);
    setActiveMessageId(surface.activeMessageId);
    setActiveViewMsgId(surface.activeViewMsgId);
    setRightPanelTab(surface.rightPanelTab);
    setRightPanelView(surface.rightPanelView);
    setSelectedStepId(surface.selectedStepId);
    setPreviewArtifact(surface.previewArtifact);
    setChartPreview(surface.chartPreview);
    setDataAnalysis(surface.dataAnalysis);
    setCreatedSkillNames(surface.createdSkillNames);
    setFilePreview(surface.filePreview);
    setFilePreviewError(surface.filePreviewError);
    setUploadedFilePath(surface.uploadedFilePath);
    setContextStatus(surface.contextStatus);
    setLoading(surface.messages.some(msg => msg.role === 'view' && msg.thinking));
  }, []);

  const resetConversationSurface = useCallback(() => {
    cacheCurrentSurface(selectedConversationRef.current);
    selectedConversationRef.current = null;
    activeRunRef.current = null;
    runManager.setActiveConversation(null);
    setMessages([]);
    setQuery('');
    setExecutionMap({});
    setActiveMessageId(null);
    setActiveViewMsgId(null);
    uploadedFilesRef.current = [];
    setUploadedFiles([]);
    setSelectedScenes([]);
    setUploadedFilePath(null);
    setFilePreview(null);
    setFilePreviewError(null);
    setChartPreview(null);
    setArtifacts([]);
    setRightPanelTab('preview');
    setStreamingSummary('');
    setSummaryComplete(false);
    setDataAnalysis(null);
    setPendingQuestion(null);
    setTaskPlan([]);
    setSelectedStepId(null);
    setPreviewArtifact(null);
    setLoading(false);
  }, [cacheCurrentSurface, runManager]);

  useEffect(
    () => () => {
      const convUid = selectedConversationRef.current;
      cacheCurrentSurface(convUid);
      runManager.detachConversation(convUid);
      activeRunRef.current = null;
    },
    [cacheCurrentSurface, runManager],
  );

  const replyQuestion = useCallback(async (requestId: string, answers: string[][]) => {
    try {
      const res = await fetch(`${process.env.API_BASE_URL ?? ''}/api/v1/chat/question/${requestId}/reply`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ answers }),
      });
      const result = await res.json().catch(() => null);
      if (res.ok && result?.success === true) {
        const run = activeRunRef.current;
        if (run?.pendingQuestionRequestId === requestId) {
          setExecutionMap(prev => {
            const current = prev[run.responseId];
            if (!current) return prev;
            let targetId: string | undefined;
            for (let index = current.steps.length - 1; index >= 0; index -= 1) {
              const step = current.steps[index];
              if (step.action?.toLowerCase() === 'question' || step.title?.toLowerCase() === 'question') {
                targetId = step.id;
                break;
              }
            }
            if (!targetId) return prev;
            return {
              ...prev,
              [run.responseId]: {
                ...current,
                steps: current.steps.map(step =>
                  step.id === targetId ? { ...step, confirmationStatus: 'confirmed' } : step,
                ),
              },
            };
          });
        }
        setPendingQuestion(null);
        return;
      }
      const detail = typeof result?.detail === 'string' ? result.detail : result?.err_msg;
      message.error(detail || '确认提交失败，请稍后重试。');
    } catch (_error) {
      message.error('无法连接服务器，确认仍未提交。请重试。');
    }
  }, []);

  const rejectQuestion = useCallback(async (requestId: string) => {
    try {
      const res = await fetch(`${process.env.API_BASE_URL ?? ''}/api/v1/chat/question/${requestId}/reject`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
      });
      const result = await res.json().catch(() => null);
      if (res.ok && result?.success === true) {
        setPendingQuestion(null);
        return;
      }
      const detail = typeof result?.detail === 'string' ? result.detail : result?.err_msg;
      message.error(detail || '取消确认失败，请稍后重试。');
    } catch (_error) {
      message.error('无法连接服务器，确认仍未取消。请重试。');
    }
  }, []);

  const requestBackendRunCancel = useCallback((run: ActiveRun, questionRequestId?: string | null) => {
    const baseUrl = process.env.API_BASE_URL ?? '';
    fetch(`${baseUrl}/api/v1/chat/react-agent/cancel`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ conv_uid: run.convUid, run_id: run.runId }),
    }).catch(() => undefined);

    if (questionRequestId) {
      fetch(`${baseUrl}/api/v1/chat/question/${questionRequestId}/reject`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
      }).catch(() => undefined);
    }
  }, []);

  const markRunCancelled = useCallback((responseId: string | null) => {
    if (responseId) {
      setExecutionMap(prev => {
        const current = prev[responseId];
        if (!current) return prev;
        const steps = current.steps.map<ExecutionStep>(step =>
          step.status === 'running' ? { ...step, status: 'cancelled' } : step,
        );
        return { ...prev, [responseId]: { ...current, steps } };
      });
      setMessages(prev =>
        prev.map(msg =>
          msg.id === responseId && msg.role === 'view'
            ? {
                ...msg,
                context: msg.context || CANCELLED_RESPONSE_TEXT,
                thinking: false,
                taskPlan: msg.taskPlan ? cancelTaskItems(msg.taskPlan) : msg.taskPlan,
                runStatus: 'cancelled',
                terminationReason: 'cancelled',
              }
            : msg,
        ),
      );
    } else {
      setExecutionMap(prev => {
        let changed = false;
        const next = Object.entries(prev).reduce<typeof prev>(
          (acc, [messageId, current]) => {
            let stepChanged = false;
            const steps = current.steps.map<ExecutionStep>(step => {
              if (step.status !== 'running') return step;
              changed = true;
              stepChanged = true;
              return { ...step, status: 'cancelled' };
            });
            acc[messageId] = stepChanged ? { ...current, steps } : current;
            return acc;
          },
          {} as typeof prev,
        );
        return changed ? next : prev;
      });
      setMessages(prev =>
        prev.map(msg =>
          msg.role === 'view' && (msg.thinking || msg.runStatus === 'running')
            ? {
                ...msg,
                context: msg.context || CANCELLED_RESPONSE_TEXT,
                thinking: false,
                taskPlan: msg.taskPlan ? cancelTaskItems(msg.taskPlan) : msg.taskPlan,
                runStatus: 'cancelled',
                terminationReason: 'cancelled',
              }
            : msg,
        ),
      );
    }
    setTaskPlan(prev => cancelTaskItems(prev));
    setPendingQuestion(null);
    setStreamingSummary('');
    setSummaryComplete(true);
    setLoading(false);
  }, []);

  const handleCancelRun = useCallback(() => {
    const run = activeRunRef.current;
    const questionRequestId = run?.pendingQuestionRequestId || pendingQuestion?.request_id;

    if (!run) {
      if (conversationId) {
        fetch(`${process.env.API_BASE_URL ?? ''}/api/v1/chat/react-agent/cancel`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ conv_uid: conversationId }),
        }).catch(() => undefined);
      }
      if (questionRequestId) {
        fetch(`${process.env.API_BASE_URL ?? ''}/api/v1/chat/question/${questionRequestId}/reject`, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
        }).catch(() => undefined);
      }
      markRunCancelled(null);
      return;
    }

    if (run.cancelled) return;
    run.cancelled = true;
    requestBackendRunCancel(run, questionRequestId);
    runManager.remove(run.runId);
    run.reader?.cancel().catch(() => undefined);
    run.controller.abort();
    activeRunRef.current = null;
    markRunCancelled(run.responseId);
    notifyChatDialogueRefresh();
  }, [conversationId, markRunCancelled, pendingQuestion?.request_id, requestBackendRunCancel, runManager]);

  const normalizeText = (value: unknown): string => {
    if (typeof value === 'string') return value;
    if (value && typeof value === 'object') {
      const todoValue = (value as Record<string, unknown>).TODO;
      if (typeof todoValue === 'string') return todoValue;
      try {
        return JSON.stringify(value);
      } catch {
        return String(value);
      }
    }
    return value == null ? '' : String(value);
  };

  /** Extract the actual created skill name from shell_interpreter output.
   *  Uses priority-based matching to avoid returning 'skill-creator' (the tool path). */
  const extractCreatedSkillName = (allText: string): string | null => {
    // Priority 1: Skill 'xxx' initialized/packaged (quoted name from output)
    const quotedSkill = allText.match(/[Ss]kill\s+['"]([\w-]+)['"]/);
    if (quotedSkill) return quotedSkill[1];

    // Priority 2: Initializing/Packaging skill: xxx
    const colonSkill = allText.match(/(?:Initializing|Packaging)\s+skill:\s*(?:skills\/)?([\w-]+)/);
    if (colonSkill) return colonSkill[1];

    // Priority 3: Created skill directory: .../skills/xxx
    const createdDir = allText.match(/Created skill directory:.*\/skills\/([\w-]+)/);
    if (createdDir) return createdDir[1];

    // Priority 4: Last skills/xxx path, filtering out 'skill-creator'
    const allPaths = [...allText.matchAll(/skills\/([\w-]+)/g)].map(m => m[1]).filter(name => name !== 'skill-creator');
    if (allPaths.length > 0) return allPaths[allPaths.length - 1];

    return null;
  };

  // Fetch Skills/DBGPTs list
  const { data: skillsList, loading: _loadingSkills } = useRequest(async () => {
    try {
      const response = await axios.get(`${process.env.API_BASE_URL ?? ''}/api/v1/skills/list`);
      // ctx-axios interceptor returns response.data directly
      if (response?.success && Array.isArray(response.data)) {
        return response.data
          .filter((item: any) => item.enabled !== false)
          .map((item: any) => ({
            id: String(item.id || item.name),
            name: normalizeText(item.name),
            description: normalizeText(item.description),
            type: item.type === 'official' ? 'official' : 'personal',
            icon:
              item.skill_type === 'data_analysis'
                ? '📊'
                : item.skill_type === 'coding'
                  ? '💻'
                  : item.skill_type === 'web_search'
                    ? '🔍'
                    : item.skill_type === 'knowledge_qa'
                      ? '📚'
                      : item.skill_type === 'chat'
                        ? '💬'
                        : '⚡',
          })) as Skill[];
      }
      return [];
    } catch (e) {
      console.error('Failed to fetch skills', e);
      return [];
    }
  });

  useEffect(() => {
    messagesEndRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages]);

  const initializedNewChatModelRef = useRef(false);

  useEffect(() => {
    if (!router.isReady || router.pathname !== '/') return;
    const rawConvId = router.query.id;
    const convId = Array.isArray(rawConvId) ? rawConvId[0] : rawConvId;
    if (!convId && !initializedNewChatModelRef.current) {
      initializedNewChatModelRef.current = true;
      resetModelToDefault();
    }
    if (convId && convId !== conversationId) {
      initializedNewChatModelRef.current = true;
      void loadConversation(convId);
    } else if (!convId && conversationId) {
      historyLoadSeqRef.current += 1;
      setHistoryLoading(false);
      // URL 中 id 消失（如点击 new_task / 探索广场），清空当前会话状态并恢复默认模型
      setConversationId(null);
      resetConversationSurface();
      resetModelToDefault();
    }
    // Only route-id changes should drive history switching; depending on conversationId would clear new chats created on `/`.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [router.isReady, router.query.id, resetConversationSurface, resetModelToDefault]);

  useEffect(() => {
    if (typeof window === 'undefined') return;

    const handleNewTask = () => {
      historyLoadSeqRef.current += 1;
      setHistoryLoading(false);
      setConversationId(null);
      resetConversationSurface();
      resetModelToDefault();
    };

    window.addEventListener(CHAT_NEW_TASK_EVENT, handleNewTask);
    return () => window.removeEventListener(CHAT_NEW_TASK_EVENT, handleNewTask);
  }, [resetConversationSurface, resetModelToDefault]);

  useEffect(() => {
    const lastView = [...messages].reverse().find(msg => msg.role === 'view');
    if (lastView?.id) {
      setActiveMessageId(lastView.id);
    }
  }, [messages]);

  useEffect(() => {
    const loadPreview = async () => {
      if (!uploadedFilePath) return;
      setFilePreviewLoading(true);
      setFilePreviewError(null);
      try {
        const res = await axios.post(`${process.env.API_BASE_URL ?? ''}/api/v1/resource/file/read`, null, {
          params: {
            conv_uid: conversationId || 'preview',
            file_key: uploadedFilePath,
          },
        });
        if (res.data?.success && res.data?.data) {
          let parsed: any;
          try {
            parsed = JSON.parse(res.data.data);
          } catch {
            parsed = res.data.data;
          }
          if (Array.isArray(parsed) && parsed.length > 0) {
            const columns = Object.keys(parsed[0] || {});
            setFilePreview({
              kind: 'table',
              file_name: uploadedFiles[0]?.name,
              file_path: uploadedFilePath,
              columns,
              rows: parsed.slice(0, 50),
              shape: [parsed.length, columns.length],
            });
          } else if (typeof parsed === 'string') {
            setFilePreview({
              kind: 'text',
              file_name: uploadedFiles[0]?.name,
              file_path: uploadedFilePath,
              text: parsed,
            });
          } else {
            setFilePreview({
              kind: 'text',
              file_name: uploadedFiles[0]?.name,
              file_path: uploadedFilePath,
              text: JSON.stringify(parsed, null, 2),
            });
          }
        } else {
          setFilePreviewError(res.data?.err_msg || '文件预览失败');
        }
      } catch (err: any) {
        setFilePreviewError(err?.message || '文件预览失败');
      } finally {
        setFilePreviewLoading(false);
      }
    };
    loadPreview();
  }, [uploadedFilePath, conversationId, uploadedFiles]);

  useEffect(() => {
    if (!filePreview || filePreview.kind !== 'table') {
      setChartPreview(null);
      return;
    }
    const rows = filePreview.rows || [];
    const columns = filePreview.columns || [];
    if (!rows.length || !columns.length) {
      setChartPreview(null);
      return;
    }
    const numericColumns = columns.filter(col => {
      const sample = rows.slice(0, 20).map(row => Number(row[col]));
      const numericCount = sample.filter(val => Number.isFinite(val)).length;
      return numericCount >= Math.max(3, Math.floor(sample.length * 0.6));
    });
    if (!numericColumns.length) {
      setChartPreview(null);
      return;
    }
    const yCol = numericColumns[0];
    const xCol = columns.find(col => col !== yCol) || '__index__';
    const data = rows.slice(0, 60).map((row, idx) => {
      const xVal = xCol === '__index__' ? idx + 1 : row[xCol];
      const yVal = Number(row[yCol]);
      return {
        x: typeof xVal === 'string' || typeof xVal === 'number' ? xVal : String(xVal ?? idx + 1),
        y: Number.isFinite(yVal) ? yVal : 0,
      };
    });
    setChartPreview({
      data,
      xField: 'x',
      yField: 'y',
      title: `${yCol} trend`,
    });
  }, [filePreview]);

  // Auto-analyze data when filePreview updates
  useEffect(() => {
    if (!filePreview || filePreview.kind !== 'table' || !filePreview.rows?.length) {
      setDataAnalysis(null);
      return;
    }

    setAnalysisLoading(true);
    try {
      const analysis = analyzeDataset(filePreview.rows, filePreview.columns);
      setDataAnalysis(analysis);
      // Auto-switch to analysis tab when data is ready
      if (analysis.length > 0) {
        setRightPanelTab('analysis');
      }
    } catch (err) {
      console.error('Data analysis failed:', err);
      setDataAnalysis(null);
    } finally {
      setAnalysisLoading(false);
    }
  }, [filePreview]);

  useEffect(() => {
    if (!activeMessageId || !filePreview) return;
    const artifactKey = `${activeMessageId}:${filePreview.file_path || filePreview.file_name || ''}`;
    if (artifactKey === lastArtifactKeyRef.current) return;
    lastArtifactKeyRef.current = artifactKey;
    const previewStepId = 'client-preview';
    setExecutionMap(prev => {
      const current = prev[activeMessageId] || { steps: [], outputs: {}, activeStepId: null, collapsed: false };
      const hasStep = current.steps.some(step => step.id === previewStepId);
      const nextSteps = hasStep
        ? current.steps.map(step => (step.id === previewStepId ? { ...step, status: 'done' as const } : step))
        : [
            ...current.steps,
            {
              id: previewStepId,
              step: current.steps.length + 1,
              title: 'Preview & Visualize',
              detail: 'Parsed file preview and prepared visual insights.',
              status: 'done' as const,
            },
          ];
      const outputs = { ...current.outputs };
      const previewOutputs: ExecutionOutput[] = [];
      if (filePreview.kind === 'table') {
        previewOutputs.push({
          output_type: 'table',
          content: {
            columns: (filePreview.columns || []).map(col => ({ title: col, dataIndex: col, key: col })),
            rows: filePreview.rows || [],
          },
        });
      } else if (filePreview.kind === 'text') {
        previewOutputs.push({ output_type: 'text', content: filePreview.text || '' });
      }
      if (chartPreview) {
        previewOutputs.push({
          output_type: 'chart',
          content: {
            data: chartPreview.data,
            xField: chartPreview.xField,
            yField: chartPreview.yField,
          },
        });
      }
      outputs[previewStepId] = previewOutputs;
      return {
        ...prev,
        [activeMessageId]: {
          ...current,
          steps: nextSteps,
          outputs,
          activeStepId: previewStepId,
        },
      };
    });
  }, [activeMessageId, filePreview, chartPreview]);

  interface Round {
    humanMsg: ChatMessage | null;
    viewMsg: ChatMessage | null;
  }

  const rounds = useMemo<Round[]>(() => {
    const result: Round[] = [];
    let i = 0;
    while (i < messages.length) {
      const msg = messages[i];
      if (msg.role === 'human') {
        const next = messages[i + 1];
        if (next && next.role === 'view') {
          result.push({ humanMsg: msg, viewMsg: next });
          i += 2;
        } else {
          result.push({ humanMsg: msg, viewMsg: null });
          i += 1;
        }
      } else if (msg.role === 'view') {
        result.push({ humanMsg: null, viewMsg: msg });
        i += 1;
      } else {
        i += 1;
      }
    }
    return result;
  }, [messages]);

  const selectedViewMsgId = useMemo(() => {
    if (activeViewMsgId) {
      const exists = rounds.some(r => r.viewMsg?.id === activeViewMsgId);
      if (exists) return activeViewMsgId;
    }
    const lastRound = rounds[rounds.length - 1];
    return lastRound?.viewMsg?.id || null;
  }, [activeViewMsgId, rounds]);

  const parseCsvLine = (line: string) => {
    const result: string[] = [];
    let current = '';
    let inQuotes = false;
    for (let i = 0; i < line.length; i++) {
      const char = line[i];
      const nextChar = line[i + 1];
      if (char === '"') {
        if (inQuotes && nextChar === '"') {
          current += '"';
          i++;
        } else {
          inQuotes = !inQuotes;
        }
      } else if (char === ',' && !inQuotes) {
        result.push(current);
        current = '';
      } else {
        current += char;
      }
    }
    result.push(current);
    return result.map(val => val.trim());
  };

  const _parseCsvText = (text: string, fileName?: string) => {
    const lines = text.split(/\r?\n/).filter(line => line.trim());
    if (!lines.length) return null;
    const header = parseCsvLine(lines[0]);
    const rows = lines.slice(1, 51).map((line, idx) => {
      const values = parseCsvLine(line);
      const row: Record<string, any> = { id: idx + 1 };
      header.forEach((col, i) => {
        row[col || `col_${i + 1}`] = values[i] ?? '';
      });
      return row;
    });
    return {
      kind: 'table' as const,
      file_name: fileName,
      columns: header.map(col => col || 'Column'),
      rows,
      shape: [lines.length - 1, header.length],
    };
  };

  const _getArtifactName = (outputType: string, content: any): string => {
    if (outputType === 'table') {
      const rowCount = content?.rows?.length || 0;
      const colCount = content?.columns?.length || 0;
      return `Data Table (${rowCount} rows × ${colCount} cols)`;
    }
    if (outputType === 'chart') {
      const chartType = content?.chartType || 'line';
      const chartTypeNames: Record<string, string> = {
        line: 'Line Chart',
        column: 'Column Chart',
        bar: 'Bar Chart',
        pie: 'Pie Chart',
        donut: 'Donut Chart',
        area: 'Area Chart',
        scatter: 'Scatter Plot',
        'dual-axes': 'Dual Axes Chart',
      };
      return content?.title || chartTypeNames[chartType] || 'Chart Visualization';
    }
    if (outputType === 'code') {
      return `Code Snippet`;
    }
    if (outputType === 'image') {
      return content?.name || 'Image';
    }
    if (outputType === 'markdown') {
      const preview = String(content).slice(0, 30);
      return `Document: ${preview}${String(content).length > 30 ? '...' : ''}`;
    }
    if (outputType === 'file') {
      return content?.name || content?.file_name || 'File';
    }
    return `${outputType} output`;
  };

  const extractCodeFileName = (code: string, stepLabel: string, index: number): string => {
    const saveMatch = code.match(/\.to_(?:excel|csv)\s*\(\s*['"]([^'"]+)['"]/);
    if (saveMatch) return saveMatch[1].split('/').pop() || saveMatch[1];
    const openMatch = code.match(/open\s*\(\s*['"]([^'"]+\.(?:py|txt|json|csv|xlsx?))['"]/);
    if (openMatch) return openMatch[1].split('/').pop() || openMatch[1];

    const savefigMatch = code.match(/savefig\s*\(\s*['"]([^'"]+)['"]/);
    if (savefigMatch) return savefigMatch[1].split('/').pop() || savefigMatch[1];

    const readMatch = code.match(/pd\.read_(?:csv|excel)\s*\(\s*['"]([^'"]+)['"]/);
    if (readMatch) {
      const srcName = (readMatch[1].split('/').pop() || readMatch[1]).replace(/\.[^.]+$/, '');
      return `analyze_${srcName}.py`;
    }

    const defMatch = code.match(/def\s+(\w+)\s*\(/);
    if (defMatch) return `${defMatch[1]}.py`;

    const classMatch = code.match(/class\s+(\w+)/);
    if (classMatch) return `${classMatch[1]}.py`;

    if (/import\s+matplotlib|plt\./.test(code)) return `visualization_${index + 1}.py`;
    if (/sns\.|import\s+seaborn/.test(code)) return `chart_${index + 1}.py`;
    if (/pd\.|import\s+pandas/.test(code)) return `data_processing_${index + 1}.py`;

    const label = stepLabel.replace(/[^a-zA-Z0-9_-]/g, '_').slice(0, 30);
    return `${label}_${index}.py`;
  };

  const extractFileReferences = (
    text: string,
  ): Array<{ name: string; downloadable: boolean; size?: number; filePath?: string }> => {
    const refs: Array<{ name: string; downloadable: boolean; size?: number; filePath?: string }> = [];
    const filePattern = /[/\w\-.:]+\.(?:xlsx|xls|csv|py|json|txt|pdf|png|jpg|jpeg|html|md)/gi;
    const matches = text.match(filePattern) || [];
    const seen = new Set<string>();
    matches.forEach(m => {
      const name = m.split('/').pop() || m;
      const lower = name.toLowerCase();
      if (!seen.has(lower)) {
        seen.add(lower);
        // Preserve full path if it looks like an absolute path
        const filePath = m.startsWith('/') ? m : undefined;
        refs.push({ name, downloadable: true, filePath });
      }
    });
    return refs;
  };

  const downloadArtifact = async (artifact: Artifact) => {
    const triggerBlobDownload = (blob: Blob, filename: string) => {
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = filename;
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
    };

    switch (artifact.type) {
      case 'image': {
        const imgUrl =
          typeof artifact.content === 'string'
            ? artifact.content
            : artifact.content?.url || artifact.content?.src || String(artifact.content);
        const resolvedUrl = imgUrl.startsWith('/images/') ? `${process.env.API_BASE_URL || ''}${imgUrl}` : imgUrl;
        try {
          const resp = await fetch(resolvedUrl);
          const blob = await resp.blob();
          const filename = artifact.name || imgUrl.split('/').pop() || 'image.png';
          triggerBlobDownload(blob, filename);
        } catch {
          const a = document.createElement('a');
          a.href = resolvedUrl;
          a.download = artifact.name || 'image.png';
          a.target = '_blank';
          document.body.appendChild(a);
          a.click();
          document.body.removeChild(a);
        }
        break;
      }
      case 'html': {
        const htmlContent =
          typeof artifact.content === 'string'
            ? artifact.content
            : artifact.content?.content || artifact.content?.html || String(artifact.content);
        const blob = new Blob([htmlContent], { type: 'text/html' });
        triggerBlobDownload(blob, artifact.name || 'report.html');
        break;
      }
      case 'code': {
        const blob = new Blob([String(artifact.content)], { type: 'text/plain' });
        triggerBlobDownload(blob, artifact.name || 'code.py');
        break;
      }
      case 'table': {
        const rows = artifact.content?.rows || [];
        const columns = artifact.content?.columns?.map((c: any) => c.dataIndex || c.key || c) || [];
        const csvContent = [
          columns.join(','),
          ...rows.map((row: any) => columns.map((col: string) => JSON.stringify(row[col] ?? '')).join(',')),
        ].join('\n');
        const blob = new Blob([csvContent], { type: 'text/csv' });
        triggerBlobDownload(blob, artifact.name?.replace(/\.\w+$/, '.csv') || 'table.csv');
        break;
      }
      case 'markdown':
      case 'summary': {
        const blob = new Blob([String(artifact.content)], { type: 'text/markdown' });
        triggerBlobDownload(blob, artifact.name || `${artifact.type}.md`);
        break;
      }
      case 'file': {
        const filePath = artifact.content?.file_path || artifact.content?.path || (artifact as any).filePath;
        if (filePath && filePath.includes('/images/')) {
          const imgName = filePath.split('/').pop();
          const resolvedUrl = `${process.env.API_BASE_URL || ''}/images/${imgName}`;
          try {
            const resp = await fetch(resolvedUrl);
            const blob = await resp.blob();
            triggerBlobDownload(blob, artifact.name || imgName || 'file');
          } catch {
            message.warning('文件暂不可下载');
          }
        } else if (filePath) {
          // Download via backend file download endpoint (for agent-created files)
          const downloadUrl = `${process.env.API_BASE_URL || ''}/api/v1/agent/files/download?file_path=${encodeURIComponent(filePath)}`;
          try {
            const resp = await fetch(downloadUrl);
            if (!resp.ok) {
              const errData = await resp.json().catch(() => ({}));
              message.warning(errData.detail || '文件暂不可下载');
              break;
            }
            const blob = await resp.blob();
            triggerBlobDownload(blob, artifact.name || filePath.split('/').pop() || 'file');
          } catch {
            message.warning('文件下载失败');
          }
        } else {
          message.warning('文件暂不可下载');
        }
        break;
      }
      default: {
        const blob = new Blob([JSON.stringify(artifact.content, null, 2)], { type: 'application/json' });
        triggerBlobDownload(blob, artifact.name || 'artifact.json');
      }
    }
  };

  const _copyToClipboard = (text: string) => {
    navigator.clipboard.writeText(text).then(() => {
      message.success('Copied to clipboard');
    });
  };

  const _getArtifactIcon = (type: ArtifactType, chartType?: ChartType) => {
    switch (type) {
      case 'table':
        return <TableOutlined className='text-blue-500' />;
      case 'chart':
        if (chartType === 'pie' || chartType === 'donut') {
          return <PieChartOutlined className='text-green-500' />;
        }
        return <BarChartOutlined className='text-green-500' />;
      case 'code':
        return <CodeOutlined className='text-purple-500' />;
      case 'image':
        return <FileImageOutlined className='text-pink-500' />;
      case 'markdown':
        return <FileTextOutlined className='text-orange-500' />;
      case 'summary':
        return <FileTextOutlined className='text-emerald-500' />;
      case 'file':
        return <FileOutlined className='text-gray-500' />;
      default:
        return <FileOutlined className='text-gray-500' />;
    }
  };

  // Build artifacts from execution data — shared between live streaming and history restore
  const buildArtifactsFromExecution = (
    messageId: string,
    execution: {
      steps: ExecutionStep[];
      outputs: Record<string, ExecutionOutput[]>;
    },
    summaryText?: string,
    filePath?: string | null,
  ): Artifact[] => {
    const finalArtifacts: Artifact[] = [];
    const now = Date.now();
    const seenCodeHashes = new Set<string>();

    if (execution) {
      const allSteps = execution.steps || [];
      allSteps.forEach(step => {
        const stepOutputs = execution.outputs[step.id] || [];
        stepOutputs.forEach((output, oIdx) => {
          if (output.output_type === 'code') {
            const codeStr = String(output.content || '').trim();
            const hash = codeStr.slice(0, 200);
            if (codeStr && !seenCodeHashes.has(hash)) {
              seenCodeHashes.add(hash);
              const fileName = extractCodeFileName(codeStr, step.action || step.id, oIdx);
              finalArtifacts.push({
                id: `${messageId}-code-${step.id}-${oIdx}`,
                type: 'code',
                name: fileName,
                content: codeStr,
                createdAt: now,
                messageId,
                stepId: step.id,
                downloadable: true,
              });
            }
          } else if (output.output_type === 'file') {
            finalArtifacts.push({
              id: `${messageId}-file-${step.id}-${oIdx}`,
              type: 'file',
              name: output.content?.name || output.content?.file_name || 'File',
              content: output.content,
              createdAt: now,
              messageId,
              stepId: step.id,
              downloadable: true,
              size: output.content?.size,
              filePath: output.content?.file_path || output.content?.path,
              rowCount: typeof output.content?.row_count === 'number' ? output.content.row_count : undefined,
              columnCount: typeof output.content?.column_count === 'number' ? output.content.column_count : undefined,
              sceneName: typeof output.content?.scene_name === 'string' ? output.content.scene_name : undefined,
              truncated: Boolean(output.content?.truncated),
            });
          } else if (output.output_type === 'html') {
            const htmlContent =
              typeof output.content === 'string'
                ? output.content
                : output.content?.content || output.content?.html || String(output.content);
            const htmlTitle = output.content?.title || 'Report';
            finalArtifacts.push({
              id: `${messageId}-html-${step.id}-${oIdx}`,
              type: 'html',
              name: `${htmlTitle}.html`,
              content: htmlContent,
              createdAt: now,
              messageId,
              stepId: step.id,
              downloadable: true,
            });
          } else if (output.output_type === 'image') {
            const imgUrl =
              typeof output.content === 'string'
                ? output.content
                : output.content?.url || output.content?.src || String(output.content);
            const imgName = imgUrl.split('/').pop() || `image_${oIdx}.png`;
            const displayName = imgName.replace(/^[a-f0-9]{8}_/, '');
            finalArtifacts.push({
              id: `${messageId}-img-${step.id}-${oIdx}`,
              type: 'image',
              name: displayName,
              content: imgUrl,
              createdAt: now,
              messageId,
              stepId: step.id,
              downloadable: true,
            });
          }
        });

        // For shell_interpreter steps, extract file paths from code/text outputs
        // and create downloadable file artifacts
        if (step.action === 'shell_interpreter') {
          // Match both absolute paths and relative filenames with extensions
          const absPathPattern = /(?:\/[\w\-.]+)+\.\w{1,10}/g;
          const relFilePattern = /(?:>|>>|\btee\b|\btouch\b)\s+([\w\-./ ]+\.\w{1,10})/g;
          const seenFilePaths = new Set<string>();
          stepOutputs.forEach(output => {
            if (output.output_type === 'code' || output.output_type === 'text') {
              const text = String(output.content || '');
              // Look for file creation patterns
              const hasFileCreation = /(?:>|>>|\btee\b|\bcat\b.*>|\bcp\b|\bmv\b|\btouch\b|\becho\b.*>)/.test(text);
              if (hasFileCreation) {
                const foundPaths: string[] = [];
                // Extract absolute paths
                const absMatches = text.match(absPathPattern) || [];
                foundPaths.push(...absMatches);
                // Extract relative paths after redirection operators
                let relMatch;
                while ((relMatch = relFilePattern.exec(text)) !== null) {
                  const p = relMatch[1].trim();
                  if (p && !p.startsWith('/')) foundPaths.push(p);
                }
                foundPaths.forEach(fp => {
                  // Normalize: strip leading ./ if present
                  const normalized = fp.replace(/^\.\//, '');
                  const fileName = normalized.split('/').pop() || normalized;
                  if (!seenFilePaths.has(fileName.toLowerCase())) {
                    seenFilePaths.add(fileName.toLowerCase());
                    const alreadyHasFile = finalArtifacts.some(
                      a => (a.type === 'file' || a.type === 'image') && a.name.toLowerCase() === fileName.toLowerCase(),
                    );
                    if (!alreadyHasFile) {
                      // Use the path as-is; backend resolves relative paths against pilot/tmp
                      finalArtifacts.push({
                        id: `${messageId}-shellfile-${step.id}-${fileName}`,
                        type: 'file',
                        name: fileName,
                        content: { name: fileName, file_path: normalized },
                        createdAt: now,
                        messageId,
                        stepId: step.id,
                        downloadable: true,
                        filePath: normalized,
                      });
                    }
                  }
                });
              }
            }
          });
        }
      });
    }

    if (summaryText) {
      const fileRefs = extractFileReferences(summaryText);
      fileRefs.forEach((ref, idx) => {
        const alreadyExists = finalArtifacts.some(a => a.name.toLowerCase() === ref.name.toLowerCase());
        if (!alreadyExists) {
          finalArtifacts.push({
            id: `${messageId}-fileref-${idx}`,
            type: 'file',
            name: ref.name,
            content: { name: ref.name, file_path: ref.filePath },
            createdAt: now,
            messageId,
            downloadable: ref.downloadable,
            filePath: ref.filePath,
            size: ref.size,
          });
        }
      });
    }

    if (filePath) {
      const uploadName = filePath.split('/').pop() || 'uploaded_file';
      const alreadyExists = finalArtifacts.some(a => a.name.toLowerCase() === uploadName.toLowerCase());
      if (!alreadyExists) {
        finalArtifacts.push({
          id: `${messageId}-upload`,
          type: 'file',
          name: uploadName,
          content: { name: uploadName, file_path: filePath },
          createdAt: now,
          messageId,
          downloadable: true,
        });
      }
    }

    // Deduplicate: for artifacts with the same name+type, keep only the last one
    const deduped: Artifact[] = [];
    const seen = new Map<string, number>();
    for (let i = finalArtifacts.length - 1; i >= 0; i--) {
      const key = `${finalArtifacts[i].type}:${finalArtifacts[i].name}`;
      if (!seen.has(key)) {
        seen.set(key, i);
        deduped.unshift(finalArtifacts[i]);
      }
    }

    return deduped;
  };

  const handleStart = async (inputQuery = query, overrideFiles?: File[] | null, overrideSkill?: Skill | null) => {
    const effectiveFiles = overrideFiles !== undefined ? overrideFiles || [] : uploadedFiles;
    const effectiveSkill = overrideSkill !== undefined ? overrideSkill : selectedSkill;
    const effectiveScenes = selectedScenes;
    if (loading) {
      handleCancelRun();
      return;
    }
    if (!inputQuery.trim() && effectiveFiles.length === 0) return;
    if (conversationId && runManager.findByConversation(conversationId)) {
      setLoading(true);
      message.info('此会话已有任务正在运行，请等待完成或停止任务。');
      return;
    }

    let finalQuery = inputQuery;
    const appCode = 'chat_react_agent';
    const chatMode = 'chat_react_agent';
    let currentUploadedFilePaths: string[] = [];
    let currentUploadedAttachments: UploadedAttachment[] = [];

    // Handle File Upload if present
    if (preloadedFilePathRef.current) {
      // Example file already copied to server - skip upload
      currentUploadedFilePaths = [preloadedFilePathRef.current];
      currentUploadedAttachments = [
        {
          attachment_id: `att_legacy_${Date.now()}`,
          filename: preloadedFilePathRef.current.split(/[\\/]/).pop() || 'attachment',
          size_bytes: 0,
          storage_path: preloadedFilePathRef.current,
        },
      ];
      setUploadedFilePath(currentUploadedFilePaths[0]);
      preloadedFilePathRef.current = null;
      finalQuery = inputQuery || 'Analyze the uploaded file.';
    } else if (effectiveFiles.length > 0) {
      const formData = new FormData();
      effectiveFiles.forEach(file => formData.append('files', file));

      try {
        const uploadRes = await axios.post(`${process.env.API_BASE_URL ?? ''}/api/v1/python/files/upload`, formData, {
          headers: { 'Content-Type': 'multipart/form-data' },
        });

        const rawResponse = uploadRes.data;
        let resData = Array.isArray(rawResponse)
          ? { success: true, data: rawResponse }
          : typeof rawResponse === 'string'
            ? { success: true, data: [rawResponse] }
            : rawResponse;
        if (
          resData?.success === undefined &&
          resData?.data &&
          typeof resData.data === 'object' &&
          !Array.isArray(resData.data)
        ) {
          resData = resData.data;
        }
        const responseAttachments = Array.isArray(resData?.attachments) ? resData.attachments : [];
        const responsePaths = Array.isArray(resData?.data)
          ? resData.data
          : typeof resData?.data === 'string' && resData.data
            ? [resData.data]
            : Array.isArray(resData?.file_paths)
              ? resData.file_paths
              : resData?.file_path
                ? [resData.file_path]
                : responseAttachments.map((item: UploadedAttachment) => item.storage_path);
        if (resData?.success !== false && responsePaths.length > 0) {
          currentUploadedFilePaths = responsePaths;
          currentUploadedAttachments =
            responseAttachments.length > 0
              ? responseAttachments
              : responsePaths.map((path: string) => ({
                  attachment_id: `att_legacy_${path}`,
                  filename: path.split(/[\\/]/).pop() || 'attachment',
                  size_bytes: 0,
                  storage_path: path,
                }));
          setUploadedFilePath(currentUploadedFilePaths[0]);
          finalQuery = inputQuery || 'Analyze the uploaded files.';
        } else {
          console.error('[Upload] unexpected response:', uploadRes.status, rawResponse);
          const responseError = resData?.err_msg || resData?.message || resData?.detail;
          const errMsg =
            (responseError && responseError !== 'Unknown error' && responseError) ||
            `HTTP ${uploadRes.status}: ${JSON.stringify(rawResponse) || 'upload response contained no file path'}`;
          message.error('File upload failed: ' + errMsg);
          return;
        }
      } catch (uploadErr: any) {
        console.error('[Upload] error:', uploadErr);
        const status = uploadErr?.response?.status;
        const responseError =
          uploadErr?.response?.data?.err_msg || uploadErr?.response?.data?.message || uploadErr?.response?.data?.detail;
        const errDetail =
          (responseError && responseError !== 'Unknown error' && responseError) ||
          (status
            ? `HTTP ${status}: ${uploadErr?.message || 'upload request failed'}`
            : uploadErr?.message && uploadErr.message !== 'Unknown error'
              ? uploadErr.message
              : 'No upload response received; inspect the browser Network panel.');
        message.error('File upload failed: ' + errDetail);
        return;
      }
    } else {
      if (uploadedFilePath) {
        setUploadedFilePath(null);
        setFilePreview(null);
      }
    }

    // Prepare conversation ID
    const currentConvId = conversationId || generateUUID();
    const isNewConversation = !conversationId;
    if (!conversationId) {
      setConversationId(currentConvId);
    }
    if (isNewConversation) {
      notifyChatDialogueUpsert(currentConvId, inputQuery);
    }

    // Calculate current order
    const currentOrder = Math.floor(messages.length / 2) + 1;

    const responseId = generateUUID();
    const runId = generateUUID();

    const humanId = generateUUID();

    // Add user message and AI placeholder message
    setMessages(prev => [
      ...prev,
      {
        id: humanId,
        role: 'human',
        context: inputQuery,
        order: currentOrder,
        attachedFile: effectiveFiles[0]
          ? {
              name: effectiveFiles[0].name,
              size: effectiveFiles[0].size,
              type: effectiveFiles[0].type,
              attachment_id: currentUploadedAttachments[0]?.attachment_id,
              format: currentUploadedAttachments[0]?.format || undefined,
            }
          : undefined,
        attachedFiles: effectiveFiles.map((file, index) => ({
          name: file.name,
          size: file.size,
          type: file.type,
          attachment_id: currentUploadedAttachments[index]?.attachment_id,
          format: currentUploadedAttachments[index]?.format || undefined,
        })),
        attachedSkill: effectiveSkill ? { name: effectiveSkill.name, id: effectiveSkill.id } : undefined,
        attachedScenes:
          effectiveScenes.length > 0
            ? effectiveScenes.map(scene => ({
                scene_id: scene.scene_id,
                name: scene.name || scene.scene_id,
              }))
            : undefined,
        attachedConnectors:
          selectedConnectors.length > 0
            ? selectedConnectors.map(c => ({
                id: c.id,
                connector_type: c.connector_type,
                display_name: c.display_name,
              }))
            : undefined,
      },
      {
        id: responseId,
        role: 'view',
        context: '',
        order: currentOrder,
        thinking: true,
        runStatus: 'running',
      },
    ]);

    setLoading(true);
    setQuery(''); // Clear input
    if (effectiveScenes.length > 0) {
      setSelectedScenes([]);
    }
    setStreamingSummary('');
    setActiveViewMsgId(responseId); // Auto-switch right panel to new round

    const controller = new AbortController();
    const activeRun: ActiveRun = {
      controller,
      reader: null,
      convUid: currentConvId,
      responseId,
      runId,
      cancelled: false,
      seenTaskPlanIds: new Set(),
      terminatedStepIds: new Set(),
      bufferedEvents: [],
    };
    activeRunRef.current = activeRun;
    runManager.register(activeRun);
    runManager.activateConversation(currentConvId);

    const isCurrentRun = () => !activeRun.cancelled && !activeRun.completed;

    setExecutionMap(prev => ({
      ...prev,
      [responseId]: {
        steps: [],
        outputs: {},
        activeStepId: null,
        collapsed: false,
        stepThoughts: {},
      },
    }));
    setActiveMessageId(responseId);

    const settleResponseState = (runningStepStatus: 'done' | 'failed' | 'cancelled' = 'done') => {
      setExecutionMap(prev => {
        const current = prev[responseId];
        if (!current) return prev;
        const steps = current.steps.map<ExecutionStep>(step => {
          if (step.status !== 'running') return step;
          return { ...step, status: runningStepStatus };
        });
        return { ...prev, [responseId]: { ...current, steps } };
      });
      setMessages(prev =>
        prev.map(msg => (msg.id === responseId && msg.role === 'view' ? { ...msg, thinking: false } : msg)),
      );
      if (activeRunRef.current?.runId === runId) {
        activeRunRef.current = null;
      }
      if (selectedConversationRef.current === currentConvId) setLoading(false);
    };

    const applyRunOutcome = (payload: any) => {
      const statusFromType = typeof payload.type === 'string' ? payload.type.replace(/^run\./, '') : undefined;
      const runStatus = normalizeReactRunStatus(payload.status || statusFromType);
      if (!runStatus) return;
      setMessages(prev =>
        prev.map(msg =>
          msg.id === responseId && msg.role === 'view'
            ? {
                ...msg,
                runStatus,
                terminationReason:
                  typeof payload.termination_reason === 'string' ? payload.termination_reason : undefined,
                errorMessage: typeof payload.error_message === 'string' ? payload.error_message : undefined,
              }
            : msg,
        ),
      );
    };

    // Build ext_info once so file, skill, and connector context stays stable during this send.
    const extInfo: Record<string, any> = {
      client_run_id: runId,
      ...(currentUploadedFilePaths.length > 0
        ? {
            file_path: currentUploadedFilePaths[0],
            file_paths: currentUploadedFilePaths,
            attachments: currentUploadedAttachments,
          }
        : {}),
      ...(effectiveSkill ? { skill_id: effectiveSkill.id, skill_name: effectiveSkill.name } : {}),
      ...(effectiveScenes.length > 0 ? { scene_ids: effectiveScenes.map(scene => scene.scene_id) } : {}),
      ...(selectedConnectors.length > 0 ? { connector_ids: selectedConnectors.map(c => c.id) } : {}),
    };
    const selectParam = appCode === 'chat_react_agent' ? '' : appCode;

    try {
      const response = await fetch(`${process.env.API_BASE_URL ?? ''}/api/v1/chat/react-agent`, {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({
          conv_uid: currentConvId,
          chat_mode: chatMode,
          model_name: model,
          user_input: finalQuery,
          temperature: 0.6,
          max_new_tokens: 4000,
          select_param: selectParam,
          ext_info: extInfo,
        }),
        signal: controller.signal,
      });

      if (!response.ok) {
        const errorPayload = await response.json().catch(() => null);
        const errorCode = typeof errorPayload?.detail?.code === 'string' ? errorPayload.detail.code : '';
        if (errorCode === 'SCENE_ACCESS_FORBIDDEN' || errorCode === 'SCENE_NOT_ACTIVE') {
          void refreshAvailableScenes({ silent: true });
        }
        const detail =
          typeof errorPayload?.detail === 'string'
            ? errorPayload.detail
            : typeof errorPayload?.detail?.message === 'string'
              ? errorPayload.detail.message
              : errorPayload?.message || response.statusText;
        throw new Error(detail || `HTTP ${response.status}`);
      }

      if (!response.body) {
        throw new Error('No response body');
      }

      const reader = response.body.getReader();
      activeRun.reader = reader;
      const decoder = new TextDecoder('utf-8');
      let buffer = '';

      const processPayload = (payload: any) => {
        if (activeRun.cancelled) return;
        if (payload.type === 'context.status') {
          const budget = Number(payload.budget ?? 0);
          if (!Number.isFinite(budget) || budget <= 0) {
            return;
          }
          const stateMap: Record<string, 'OK' | 'WARNING' | 'ERROR'> = {
            normal: 'OK',
            warning: 'WARNING',
            error: 'ERROR',
            critical: 'ERROR',
            overflow: 'ERROR',
          };
          const nextContextStatus: ContextStatus = {
            state: stateMap[payload.state] || 'OK',
            used_tokens: payload.used ?? 0,
            max_tokens: budget,
            usage_percent: (payload.ratio ?? 0) * 100,
            layer: payload.compact_layer ?? null,
          };
          setContextStatus(nextContextStatus);
          persistContextStatus(nextContextStatus);
          return;
        }
        if (payload.type === 'final.chunk') {
          const content = typeof payload.content === 'string' ? payload.content : '';
          if (!content) return;
          setExecutionMap(prev => {
            const current = prev[responseId];
            if (!current) return prev;
            const parent = current.steps.find(step => step.action === 'final_response');
            if (!parent) return prev;
            const steps = current.steps.map(step =>
              step.action === 'final_response_thought' && step.parentId === parent.id
                ? { ...step, status: 'done' as const, detail: t('click_to_view_thinking') }
                : step,
            );
            return { ...prev, [responseId]: { ...current, steps } };
          });
          setMessages(prev =>
            prev.map(msg =>
              msg.id === responseId && msg.role === 'view'
                ? { ...msg, context: `${msg.context || ''}${content}` }
                : msg,
            ),
          );
          setStreamingSummary(prev => `${prev}${content}`);
          setSummaryComplete(false);
          if (!selectedStepIdRef.current || rightPanelViewRef.current !== 'execution') {
            setRightPanelTab('summary');
            setRightPanelView('summary');
          }
          return;
        }
        if (payload.type === 'attachment.status') {
          const statuses = Array.isArray(payload.attachments) ? payload.attachments : [];
          setMessages(prev =>
            prev.map(msg => {
              if (msg.id !== humanId || msg.role !== 'human' || !msg.attachedFiles) return msg;
              const nextFiles = msg.attachedFiles.map(file => {
                const status = statuses.find(
                  (item: any) => item.attachment_id && item.attachment_id === file.attachment_id,
                );
                return status
                  ? {
                      ...file,
                      format: status.format || file.format,
                      parse_status: status.status,
                      parse_warnings: status.warnings || [],
                      block_count: status.block_count,
                      page_count: status.page_count,
                      slide_count: status.slide_count,
                    }
                  : file;
              });
              return {
                ...msg,
                attachedFiles: nextFiles,
                attachedFile: nextFiles[0],
              };
            }),
          );
          return;
        }
        if (payload.type === 'ask_data.stage') {
          const callId = getAskDataCallId(payload);
          const isQueryLifecycleStage = ['query', 'formatting'].includes(String(payload.stage || ''));
          const id = isQueryLifecycleStage
            ? getAskDataStageId(callId, 'query')
            : textValue(payload.node_id) || getAskDataStageId(callId, payload.stage);
          const eventSceneId = textValue(payload.scene_id);
          const eventSceneName = textValue(payload.scene_name || payload.name || payload.display_name);
          const sceneNameLookup =
            eventSceneId && eventSceneName
              ? { ...askDataSceneNameByIdRef.current, [eventSceneId]: eventSceneName }
              : askDataSceneNameByIdRef.current;
          if (eventSceneId && eventSceneName && askDataSceneNameByIdRef.current[eventSceneId] !== eventSceneName) {
            askDataSceneNameByIdRef.current = sceneNameLookup;
            setAskDataSceneNameById(prev => ({ ...prev, [eventSceneId]: eventSceneName }));
          }
          const stageSceneId = eventSceneId || getAskDataStageSceneId(payload.stage, payload.title, payload.detail);
          const stageTitle = normalizeAskDataVisibleText(payload.title, sceneNameLookup, stageSceneId) || payload.title;
          const stageDetailText = normalizeAskDataVisibleText(payload.detail, sceneNameLookup, stageSceneId);
          const stageStatus: ExecutionStep['status'] =
            payload.status === 'failed' || payload.status === 'error'
              ? 'failed'
              : payload.status === 'cancelled'
                ? 'cancelled'
                : payload.status === 'done' || payload.status === 'succeeded' || payload.status === 'skipped'
                  ? 'done'
                  : payload.status && payload.status !== 'running'
                    ? 'failed'
                    : 'running';
          const stageResultStatus = String(payload.result?.status || '').toLowerCase();
          const deferFormattingCompletion = payload.stage === 'formatting' && stageStatus === 'done';
          const successfulQueryTerminal =
            payload.stage === 'query' &&
            stageStatus === 'done' &&
            ['succeeded', 'partial_succeeded'].includes(stageResultStatus);
          const visibleStageStatus: ExecutionStep['status'] = deferFormattingCompletion ? 'running' : stageStatus;
          const visibleStageTitle = deferFormattingCompletion
            ? '正在整理查询结果'
            : successfulQueryTerminal
              ? stageResultStatus === 'partial_succeeded'
                ? '查询部分成功'
                : '查询成功'
              : payload.stage === 'query' && stageStatus === 'running'
                ? '正在查询业务数据'
                : payload.stage === 'formatting' && stageStatus === 'running'
                  ? '正在整理查询结果'
                  : stageTitle;
          const visibleStageDetail = deferFormattingCompletion
            ? '查询结果已整理，正在完成查询'
            : successfulQueryTerminal
              ? '查询已完成，正在汇总结果信息'
              : payload.stage === 'formatting' && stageStatus === 'running'
                ? '正在整理查询结果'
                : stageDetailText;
          const stageDetail = visibleStageDetail || 'AskData';
          const stageOutputs = buildAskDataStageOutput(
            {
              stage: payload.stage,
              title: visibleStageTitle,
              detail: visibleStageDetail,
              status: visibleStageStatus,
              duration_ms: payload.duration_ms,
              scene: eventSceneId
                ? {
                    scene_id: eventSceneId,
                    name: eventSceneName,
                    ...(payload.result || {}),
                    error: payload.error?.message,
                  }
                : undefined,
              resultPayload: payload.result,
              error: payload.error,
            },
            sceneNameLookup,
          );
          setExecutionMap(prev => {
            const current = prev[responseId] || {
              steps: [],
              outputs: {},
              activeStepId: null,
              collapsed: false,
              stepThoughts: {},
            };
            const baseSteps = current.steps.map(step =>
              step.status === 'running' && String(step.action || '').toLowerCase() === 'react_thinking'
                ? { ...step, status: 'done' as const }
                : step,
            );
            const steps = baseSteps.some(step => step.id === id)
              ? baseSteps.map(step =>
                  step.id === id
                    ? {
                        ...step,
                        title: visibleStageTitle,
                        detail: stageDetail,
                        status: visibleStageStatus,
                        stage: isQueryLifecycleStage ? 'query' : payload.stage,
                        scope: payload.scope,
                        taskId: payload.task_id,
                        startedAt:
                          isQueryLifecycleStage && payload.stage === 'formatting' ? step.startedAt : payload.started_at,
                        endedAt: deferFormattingCompletion ? step.endedAt : payload.ended_at || step.endedAt,
                        durationMs: deferFormattingCompletion
                          ? step.durationMs
                          : typeof payload.duration_ms === 'number'
                            ? payload.duration_ms
                            : step.durationMs,
                        result: payload.result || step.result,
                        error: payload.error || step.error,
                        scene: eventSceneId ? { scene_id: eventSceneId, name: eventSceneName } : step.scene,
                      }
                    : step,
                )
              : [
                  ...baseSteps,
                  {
                    id,
                    step: baseSteps.length + 1,
                    title: visibleStageTitle || '正在查询业务数据',
                    detail: stageDetail,
                    status: visibleStageStatus,
                    action: getAskDataStageAction(),
                    askDataCallId: callId,
                    parentId:
                      payload.parent_node_id || (payload.stage !== 'query' ? `ask-data-${callId}-query` : undefined),
                    stage: isQueryLifecycleStage ? 'query' : payload.stage,
                    scope: payload.scope,
                    taskId: payload.task_id,
                    startedAt: payload.started_at,
                    endedAt: payload.ended_at,
                    durationMs: typeof payload.duration_ms === 'number' ? payload.duration_ms : undefined,
                    result: payload.result,
                    error: payload.error,
                    scene: eventSceneId ? { scene_id: eventSceneId, name: eventSceneName } : undefined,
                  },
                ];
            return {
              ...prev,
              [responseId]: {
                ...current,
                steps,
                activeStepId: isQueryLifecycleStage ? id : current.activeStepId,
                outputs: {
                  ...current.outputs,
                  [id]: stageOutputs.some(output => output.output_type === 'table')
                    ? stageOutputs
                    : [
                        ...stageOutputs,
                        ...(current.outputs[id] || []).filter(output => output.output_type === 'table'),
                      ],
                },
              },
            };
          });
          return;
        }
        if (payload.type === 'ask_data.result') {
          const askDataResult = payload as AskDataQueryResponse;
          const resultSceneNameById = buildAskDataSceneNameLookup(askDataResult, askDataSceneNameByIdRef.current);
          askDataSceneNameByIdRef.current = { ...askDataSceneNameByIdRef.current, ...resultSceneNameById };
          setAskDataSceneNameById(prev => ({ ...prev, ...resultSceneNameById }));
          const resultScenes = getAskDataSceneResults(askDataResult);
          const resultRowCount = resultScenes.reduce(
            (total: number, scene: any) => total + (Number(scene?.row_count) || 0),
            0,
          );
          const resultStatus = String(askDataResult.status || '').toLowerCase();
          const queryNodeId = getAskDataStageId(getAskDataCallId(askDataResult), 'query');
          setExecutionMap(prev => {
            const current = prev[responseId];
            if (!current) return prev;
            const stepsWithAskDataStages = mergeAskDataFallbackSteps(current.steps, askDataResult, resultSceneNameById);
            const outputsWithAskDataStages = stepsWithAskDataStages.reduce<Record<string, ExecutionOutput[]>>(
              (acc, step: any) => {
                if (
                  String(step?.id || '').startsWith('ask-data-') &&
                  Array.isArray(step.outputs) &&
                  step.outputs.length
                ) {
                  acc[step.id] = step.outputs;
                }
                return acc;
              },
              { ...current.outputs },
            );
            if (['succeeded', 'partial_succeeded'].includes(resultStatus)) {
              const resultOutputs = buildAskDataResultOutputs(askDataResult, resultSceneNameById);
              const existingTables = (outputsWithAskDataStages[queryNodeId] || []).filter(
                output => output.output_type === 'table',
              );
              outputsWithAskDataStages[queryNodeId] = resultOutputs.some(output => output.output_type === 'table')
                ? resultOutputs
                : [...resultOutputs, ...existingTables];
            }
            return {
              ...prev,
              [responseId]: {
                ...current,
                steps: stepsWithAskDataStages.map(step => {
                  if (step.id === queryNodeId) {
                    if (['succeeded', 'partial_succeeded'].includes(resultStatus)) {
                      return {
                        ...step,
                        title: resultStatus === 'partial_succeeded' ? '查询部分成功' : '查询成功',
                        detail: `已获取 ${resultScenes.length} 个场景、${resultRowCount} 行结果`,
                        status: 'done',
                        result: askDataResult,
                      };
                    }
                    if (resultStatus === 'clarification_required') {
                      return {
                        ...step,
                        title: '需要补充查询条件',
                        detail: askDataResult.clarification?.question || '请补充查询条件',
                        status: 'done',
                        result: askDataResult,
                      };
                    }
                    return {
                      ...step,
                      title: resultStatus === 'cancelled' ? '查询已取消' : '查询未完成',
                      detail: askDataResult.errors?.[0]?.message || '请查看查询错误',
                      status: resultStatus === 'cancelled' ? 'cancelled' : 'failed',
                      result: askDataResult,
                    };
                  }
                  return step.action === 'ask_data_query' && step.status === 'running'
                    ? { ...step, status: 'done' }
                    : step;
                }),
                outputs: outputsWithAskDataStages,
              },
            };
          });
          setMessages(prev =>
            prev.map(msg => (msg.id === responseId && msg.role === 'view' ? { ...msg, askDataResult } : msg)),
          );
          return;
        }
        if (payload.type === 'question.asked') {
          activeRun.pendingQuestionRequestId = payload.request_id;
          setPendingQuestion(payload);
          return;
        }
        if (payload.type === 'question.replied' || payload.type === 'question.rejected') {
          activeRun.pendingQuestionRequestId = null;
          setPendingQuestion(null);
          return;
        }
        if (payload.type === 'plan.update') {
          if (Array.isArray(payload.tasks)) {
            const planId = typeof payload.plan_id === 'string' ? payload.plan_id : '';
            const revision = Number(payload.revision);
            const sequence = Number(payload.sequence);
            const previousVersion = activeRun.taskPlanVersion;
            if (planId && activeRun.seenTaskPlanIds.has(planId) && previousVersion?.planId !== planId) {
              return;
            }
            if (
              planId &&
              previousVersion?.planId === planId &&
              Number.isFinite(sequence) &&
              (sequence <= previousVersion.sequence || revision < previousVersion.revision)
            ) {
              return;
            }
            if (planId) {
              if (previousVersion?.planId && previousVersion.planId !== planId) {
                activeRun.seenTaskPlanIds.add(previousVersion.planId);
              }
              activeRun.seenTaskPlanIds.add(planId);
              if (Number.isFinite(revision) && Number.isFinite(sequence)) {
                activeRun.taskPlanVersion = { planId, revision, sequence };
              }
            }
            const nextTasks = payload.tasks as TaskItem[];
            setTaskPlan(nextTasks);
            const todoMeta = getTodoProgressMeta(nextTasks);
            const { done, total } = todoMeta;
            setExecutionMap(prev => {
              const current = prev[responseId];
              if (!current) return prev;
              let latestTodoIndex = -1;
              for (let index = current.steps.length - 1; index >= 0; index -= 1) {
                const step = current.steps[index];
                if (step.action === 'todowrite' || step.title?.startsWith('TODO::')) {
                  latestTodoIndex = index;
                  break;
                }
              }
              if (latestTodoIndex < 0) return prev;
              const steps = current.steps.map((step, index) =>
                index === latestTodoIndex
                  ? { ...step, title: `TODO::${todoMeta.state}:${done}/${total}`, todoMeta }
                  : step,
              );
              return { ...prev, [responseId]: { ...current, steps } };
            });
            setMessages(prev =>
              prev.map(msg => {
                if (msg.id !== responseId || msg.role !== 'view') return msg;
                return { ...msg, taskPlan: nextTasks };
              }),
            );
          }
          return;
        }
        if (typeof payload.type === 'string' && payload.type.startsWith('run.')) {
          applyRunOutcome(payload);
          if (payload.type !== 'run.cancelled') {
            return;
          }
          activeRun.cancelled = true;
          if (activeRunRef.current?.runId === runId) activeRunRef.current = null;
          runManager.remove(runId);
          markRunCancelled(responseId);
          notifyChatDialogueRefresh();
          return;
        }
        if (payload.type === 'step.start') {
          const id = payload.id || `${payload.step}`;
          if (activeRun.terminatedStepIds.has(id)) return;
          setExecutionMap(prev => {
            const current = prev[responseId] || {
              steps: [],
              outputs: {},
              activeStepId: null,
              collapsed: false,
              stepThoughts: {},
            };
            const existingThoughts = current.stepThoughts || {};
            const nextThoughts = existingThoughts;
            // Check if step already exists - if so, update it (especially phase) instead of creating duplicate
            const existingStepIndex = current.steps.findIndex(s => s.id === id);
            let nextSteps;
            if (existingStepIndex >= 0) {
              // Update existing step with new title/phase
              nextSteps = current.steps.map((step, idx) =>
                idx === existingStepIndex
                  ? {
                      ...step,
                      title: payload.title,
                      detail: payload.detail,
                      phase: payload.phase ?? step.phase,
                      action: payload.action || step.action,
                      todoMeta: payload.todo_meta || step.todoMeta,
                      status: 'running' as const,
                    }
                  : step.status === 'running'
                    ? { ...step, status: 'done' as const }
                    : step,
              );
            } else {
              // New step - mark running steps as done and add new step
              nextSteps = [
                ...current.steps.map(item => (item.status === 'running' ? { ...item, status: 'done' as const } : item)),
                {
                  id,
                  step: payload.step,
                  title: payload.title,
                  detail: payload.detail,
                  phase: payload.phase,
                  todoMeta: payload.todo_meta,
                  status: 'running' as const,
                  action: payload.action,
                  confirmationStatus: undefined,
                },
              ];
            }
            return {
              ...prev,
              [responseId]: {
                ...current,
                steps: nextSteps,
                outputs: { ...current.outputs, [id]: current.outputs[id] || [] },
                stepThoughts: nextThoughts,
                // Only auto-focus for existing step updates.
                // New placeholder steps wait for step.meta to get real content before stealing focus.
                activeStepId: existingStepIndex >= 0 ? id : current.activeStepId || id,
              },
            };
          });
          setActiveMessageId(responseId);
        } else if (payload.type === 'step.meta') {
          if (payload.action && payload.action.toLowerCase() === 'terminate') {
            activeRun.terminatedStepIds.add(payload.id);
            setExecutionMap(prev => {
              const current = prev[responseId];
              if (!current) return prev;
              const nextSteps = current.steps.filter(item => item.id !== payload.id);
              const nextActiveStepId = current.activeStepId === payload.id ? null : current.activeStepId;
              return {
                ...prev,
                [responseId]: { ...current, steps: nextSteps, activeStepId: nextActiveStepId },
              };
            });
            return;
          }
          // Clear manual step selection so the right panel auto-tracks this step
          if (payload.action) {
            setSelectedStepId(null);
          }
          setExecutionMap(prev => {
            const current = prev[responseId];
            if (!current) return prev;
            // Build detail from action only (thought goes to stepThoughts)
            let nextSteps = current.steps.map(item => {
              if (item.id !== payload.id) return item;
              const parts = [] as string[];
              if (payload.action) {
                parts.push(`Action: ${payload.action}`);
                if (
                  payload.action !== 'code_interpreter' &&
                  payload.action !== 'shell_interpreter' &&
                  payload.action_input
                ) {
                  const inputStr =
                    typeof payload.action_input === 'string'
                      ? payload.action_input
                      : JSON.stringify(payload.action_input, null, 2);
                  parts.push(`Action Input: ${inputStr}`);
                }
              }
              return {
                ...item,
                title: payload.title || item.title,
                detail: parts.join('\n') || item.detail,
                action: payload.action || item.action,
                actionInput: payload.action_input || item.actionInput,
                askDataCallId: payload.ask_data_call_id || item.askDataCallId,
                askDataReused: Boolean(payload.ask_data_reused || item.askDataReused),
                durationMs: typeof payload.duration_ms === 'number' ? payload.duration_ms : item.durationMs,
                todoMeta: payload.todo_meta || item.todoMeta,
              };
            });
            // Only explicit thought-stream events populate the thought bubble.
            // Action intention and reason remain execution metadata.
            const displayThought = typeof payload.thought === 'string' ? payload.thought : '';
            const nextThoughts = displayThought
              ? {
                  ...current.stepThoughts,
                  [payload.id]: current.stepThoughts?.[payload.id] || displayThought,
                }
              : current.stepThoughts;
            let nextActiveStepId = payload.action ? payload.id : current.activeStepId;
            if (String(payload.action || '').toLowerCase() === 'ask_data_query') {
              const question = normalizeAskDataActionInput(payload.action_input);
              const existingAskDataStep = nextSteps.find(
                item =>
                  item.id !== payload.id &&
                  String(item.action || '').toLowerCase() === 'ask_data_query' &&
                  question &&
                  normalizeAskDataActionInput(item.actionInput) === question,
              );
              if (payload.ask_data_reused || existingAskDataStep) {
                nextSteps = nextSteps.filter(item => item.id !== payload.id);
                nextActiveStepId = existingAskDataStep?.id || current.activeStepId;
              } else if (payload.ask_data_call_id) {
                const callId = getAskDataCallId({ call_id: payload.ask_data_call_id });
                const stagePrefix = `ask-data-${callId}-`;
                const parentStep = nextSteps.find(item => item.id === payload.id);
                const stepsWithoutParent = nextSteps.filter(item => item.id !== payload.id);
                const firstStageIndex = stepsWithoutParent.findIndex(item => item.id.startsWith(stagePrefix));
                if (parentStep && firstStageIndex >= 0) {
                  nextSteps = [
                    ...stepsWithoutParent.slice(0, firstStageIndex),
                    parentStep,
                    ...stepsWithoutParent.slice(firstStageIndex),
                  ];
                }
              }
              nextSteps = nextSteps.map((item, index) => ({ ...item, step: index + 1 }));
            }
            return {
              ...prev,
              [responseId]: {
                ...current,
                steps: nextSteps,
                stepThoughts: nextThoughts,
                activeStepId: nextActiveStepId,
              },
            };
          });
        } else if (payload.type === 'step.output') {
          if (activeRun.terminatedStepIds.has(payload.id || '')) return;
          setExecutionMap(prev => {
            const current = prev[responseId];
            if (!current) return prev;
            const targetId = current.activeStepId;
            if (!targetId) return prev;
            const nextSteps = current.steps.map(item => {
              if (item.id !== targetId) return item;
              const detail = `${item.detail}\n${payload.detail}`.trim();
              return { ...item, detail };
            });
            return { ...prev, [responseId]: { ...current, steps: nextSteps } };
          });
        } else if (payload.type === 'step.chunk') {
          const id = payload.id;
          if (activeRun.terminatedStepIds.has(id || '')) return;
          setExecutionMap(prev => {
            const current = prev[responseId];
            if (!current) return prev;
            const targetId = id || current.activeStepId;
            if (!targetId) return prev;
            const list = current.outputs[targetId] ? [...current.outputs[targetId]] : [];
            list.push({ output_type: payload.output_type, content: payload.content });
            return {
              ...prev,
              [responseId]: {
                ...current,
                outputs: { ...current.outputs, [targetId]: list },
              },
            };
          });

          // Artifacts are now generated at task completion (final event),
          // not during streaming — to avoid showing intermediate outputs as artifacts
        } else if (payload.type === 'step.done') {
          const id = payload.id;
          if (activeRun.terminatedStepIds.has(id || '')) return;
          setExecutionMap(prev => {
            const current = prev[responseId];
            if (!current) return prev;
            const targetId = id || current.activeStepId;
            if (!targetId) return prev;
            const nextSteps = current.steps.map(item =>
              item.id === targetId
                ? {
                    ...item,
                    status: payload.status || 'done',
                    durationMs: typeof payload.duration_ms === 'number' ? payload.duration_ms : item.durationMs,
                    errorType: payload.error_type || item.errorType,
                    errorMessage: payload.error_message || item.errorMessage,
                  }
                : item.parentId === targetId && item.action === 'final_response_thought'
                  ? { ...item, status: 'done' as const, detail: t('click_to_view_thinking') }
                  : item,
            );
            return { ...prev, [responseId]: { ...current, steps: nextSteps } };
          });
        } else if (payload.type === 'step.retry_resolved') {
          const id = payload.id;
          if (!id) return;
          setExecutionMap(prev => {
            const current = prev[responseId];
            if (!current) return prev;
            return {
              ...prev,
              [responseId]: {
                ...current,
                steps: current.steps.map(item => (item.id === id ? { ...item, retryResolved: true } : item)),
              },
            };
          });
        } else if (payload.type === 'step.thought') {
          const content = payload.content || '';
          let normalizedThought = '';
          if (typeof content === 'string') {
            normalizedThought = content;
          } else if (content && typeof content === 'object') {
            const todoValue = (content as Record<string, unknown>).TODO;
            if (typeof todoValue === 'string') {
              normalizedThought = todoValue;
            } else {
              try {
                normalizedThought = JSON.stringify(content);
              } catch {
                normalizedThought = String(content);
              }
            }
          }
          if (normalizedThought) {
            setExecutionMap(prev => {
              const current = prev[responseId];
              if (!current) return prev;
              const targetId = payload.id || current.activeStepId || 'initial';
              const parent = current.steps.find(step => step.id === targetId && step.action === 'final_response');
              if (parent) {
                const thoughtStepId = `${parent.id}-thought`;
                const existingThought = current.steps.find(step => step.id === thoughtStepId);
                const existingOutput = (current.outputs[thoughtStepId] || []).find(
                  output => output.output_type === 'markdown',
                );
                const thoughtText = `${String(existingOutput?.content || '')}${normalizedThought}`;
                const thoughtStep: ExecutionStep = existingThought
                  ? {
                      ...existingThought,
                      detail: t('thinking_process_streaming'),
                      status: 'running',
                    }
                  : {
                      id: thoughtStepId,
                      step: parent.step + 1,
                      title: t('thinking_process'),
                      detail: t('thinking_process_streaming'),
                      status: 'running',
                      action: 'final_response_thought',
                      parentId: parent.id,
                    };
                const steps = [...current.steps];
                const thoughtIndex = steps.findIndex(step => step.id === thoughtStepId);
                if (thoughtIndex >= 0) {
                  steps[thoughtIndex] = thoughtStep;
                } else {
                  const parentIndex = steps.findIndex(step => step.id === parent.id);
                  steps.splice(parentIndex + 1, 0, thoughtStep);
                }
                const numberedSteps = steps.map((step, index) => ({ ...step, step: index + 1 }));
                return {
                  ...prev,
                  [responseId]: {
                    ...current,
                    steps: numberedSteps,
                    outputs: {
                      ...current.outputs,
                      [thoughtStepId]: [{ output_type: 'markdown', content: thoughtText }],
                    },
                  },
                };
              }
              return {
                ...prev,
                [responseId]: {
                  ...current,
                  stepThoughts: {
                    ...current.stepThoughts,
                    [targetId]: (current.stepThoughts?.[targetId] || '') + normalizedThought,
                  },
                },
              };
            });
          }
        } else if (payload.type === 'final') {
          applyRunOutcome(payload);
          const finalStepStatus: ExecutionStep['status'] =
            payload.status === 'failed' || payload.status === 'incomplete'
              ? 'failed'
              : payload.status === 'cancelled'
                ? 'cancelled'
                : 'done';
          settleResponseState(finalStepStatus);
          notifyChatDialogueRefresh();
          const summaryText = cleanFinalContent(payload.content || '');
          setMessages(prev =>
            prev.map(msg => {
              if (msg.id !== responseId || msg.role !== 'view') return msg;
              return {
                ...msg,
                context: summaryText,
                thinking: false,
                runStatus: normalizeReactRunStatus(payload.status) || msg.runStatus,
                terminationReason:
                  typeof payload.termination_reason === 'string' ? payload.termination_reason : msg.terminationReason,
                errorMessage: typeof payload.error_message === 'string' ? payload.error_message : msg.errorMessage,
              };
            }),
          );
          setTaskPlan([]);
          setActiveMessageId(responseId);
          setStreamingSummary(summaryText);
          setSummaryComplete(true);

          if (summaryText) {
            if (!selectedStepIdRef.current || rightPanelViewRef.current !== 'execution') {
              setRightPanelTab('summary');
              setRightPanelView('summary');
            }

            setExecutionMap(currentExecMap => {
              const execution = currentExecMap[responseId];
              const deduped = buildArtifactsFromExecution(
                responseId,
                execution || { steps: [], outputs: {} },
                summaryText,
                uploadedFilePath,
              );

              setArtifacts(prevArtifacts => {
                const filtered = prevArtifacts.filter(a => a.messageId !== responseId);
                const newArtifacts = [...filtered, ...deduped];

                // Auto-select the first HTML artifact for preview, or image if no HTML
                const htmlArtifact = deduped.find(a => a.type === 'html');
                if (htmlArtifact) {
                  setPreviewArtifact(htmlArtifact as Artifact);
                  setRightPanelView('html-preview');
                } else {
                  const imgArtifact = deduped.find(a => a.type === 'image');
                  if (imgArtifact) {
                    setPreviewArtifact(imgArtifact as Artifact);
                    setRightPanelView('image-preview');
                  }
                }

                return newArtifacts;
              });

              // Detect skill creation from shell_interpreter steps
              if (execution) {
                const isSkillPackageStep = (s: ExecutionStep) => {
                  if (s.action !== 'shell_interpreter') return false;
                  // Check detail, actionInput, and outputs for package_skill/init_skill
                  const detailHas = s.detail?.includes('package_skill') || s.detail?.includes('init_skill');
                  const inputHas = s.actionInput?.includes('package_skill') || s.actionInput?.includes('init_skill');
                  const outputTexts = (execution.outputs[s.id] || []).map(o => String(o.content)).join(' ');
                  const outputHas =
                    outputTexts.includes('package_skill') ||
                    outputTexts.includes('init_skill') ||
                    outputTexts.includes('Successfully packaged');
                  return detailHas || inputHas || outputHas;
                };
                const skillStep = (execution.steps || []).find(isSkillPackageStep);
                if (skillStep) {
                  // Extract skill name from actionInput, detail, or outputs
                  const allText = [
                    skillStep.actionInput || '',
                    skillStep.detail || '',
                    ...(execution.outputs[skillStep.id] || []).map(o => String(o.content)),
                  ].join(' ');
                  const skillName = extractCreatedSkillName(allText);
                  if (skillName) {
                    setCreatedSkillNames(prev => ({ ...prev, [responseId]: skillName }));
                    setRightPanelView('skill-preview');
                  }
                }
              }

              return currentExecMap;
            });
          }
        } else if (payload.type === 'done') {
          settleResponseState();
        }
      };

      activeRun.processPayload = processPayload;

      const processEvent = (raw: string) => {
        if (!raw.startsWith('data:')) return;
        const data = raw.slice(5).trim();
        if (!data) return;
        let payload: any;
        try {
          payload = JSON.parse(data);
        } catch (_err) {
          return;
        }
        runManager.dispatch(runId, payload);
      };

      // eslint-disable-next-line no-constant-condition
      while (true) {
        if (!isCurrentRun()) break;
        const { done, value } = await reader.read();
        if (!isCurrentRun()) break;
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const parts = buffer.split('\n\n');
        buffer = parts.pop() || '';
        parts.forEach(processEvent);
      }
      if (buffer.trim() && isCurrentRun()) {
        processEvent(buffer);
      }
      if (isCurrentRun() && selectedConversationRef.current === currentConvId) {
        settleResponseState();
      }
      if (isCurrentRun()) notifyChatDialogueRefresh();
      runManager.complete(runId);
    } catch (err: any) {
      if (err?.name === 'AbortError' || activeRun.cancelled) {
        runManager.remove(runId);
        if (selectedConversationRef.current === currentConvId) markRunCancelled(responseId);
        return;
      }
      if (!isCurrentRun()) return;
      const errorMessage = err?.message || 'Failed to get response';
      const updateFailedSnapshot = (snapshot: ConversationSurfaceSnapshot) => {
        snapshot.messages = snapshot.messages.map(msg =>
          msg.id === responseId && msg.role === 'view'
            ? {
                ...msg,
                context: errorMessage,
                thinking: false,
                runStatus: 'failed',
                terminationReason: 'frontend_exception',
                errorMessage,
              }
            : msg,
        );
        const execution = snapshot.executionMap[responseId];
        if (execution) {
          snapshot.executionMap = {
            ...snapshot.executionMap,
            [responseId]: {
              ...execution,
              steps: execution.steps.map((step: ExecutionStep) =>
                step.status === 'running' ? { ...step, status: 'failed' } : step,
              ),
            },
          };
        }
      };

      if (activeRun.processPayload) {
        runManager.dispatch(runId, {
          type: 'run.failed',
          status: 'failed',
          termination_reason: 'frontend_exception',
          error_message: errorMessage,
        });
        runManager.dispatch(runId, {
          type: 'final',
          status: 'failed',
          termination_reason: 'frontend_exception',
          error_message: errorMessage,
          content: errorMessage,
        });
      } else {
        if (selectedConversationRef.current === currentConvId) {
          settleResponseState('failed');
          setMessages(prev =>
            prev.map(msg =>
              msg.id === responseId && msg.role === 'view'
                ? {
                    ...msg,
                    context: errorMessage,
                    thinking: false,
                    runStatus: 'failed',
                    terminationReason: 'frontend_exception',
                    errorMessage,
                  }
                : msg,
            ),
          );
        } else {
          const snapshot = runManager.getSurface<ConversationSurfaceSnapshot>(currentConvId);
          if (snapshot) updateFailedSnapshot(snapshot);
        }
      }
      if (selectedConversationRef.current === currentConvId) message.error(errorMessage);
      notifyChatDialogueRefresh();
      runManager.complete(runId);
    }
  };

  // Clear chat history
  const restoreFromHistory = (
    historyMessages: Array<{ role: string; context: string; order?: number; model_name?: string }>,
  ) => {
    setExecutionMap({});
    setActiveMessageId(null);
    setActiveViewMsgId(null);
    setArtifacts([]);
    setStreamingSummary('');
    setSummaryComplete(false);

    const newMessages: ChatMessage[] = [];
    const newExecutionMap: typeof executionMap = {};
    const allArtifacts: Artifact[] = [];
    const restoredSkillNames: Record<string, string> = {};

    historyMessages.forEach(msg => {
      if (msg.role === 'human') {
        newMessages.push({ id: generateUUID(), role: 'human', context: msg.context, order: msg.order });
      } else if (msg.role === 'view') {
        const viewId = generateUUID();
        let payload: any = null;
        try {
          payload = JSON.parse(msg.context);
        } catch {
          /* ignore parse failure */
        }

        if (payload && (payload.version === 1 || payload.version === 2) && payload.type === 'react-agent') {
          const historyPayloadSteps = expandAskDataHistorySteps(payload.steps || [], askDataSceneNameByIdRef.current);
          const restoredTaskPlan: TaskItem[] = Array.isArray(payload.task_plan)
            ? payload.task_plan
            : Array.isArray(payload.tasks)
              ? payload.tasks
              : [];
          const restoredTodoMeta = getTodoProgressMeta(restoredTaskPlan);
          const steps: ExecutionStep[] = historyPayloadSteps.map((s: any, idx: number) => {
            const historyStatus: ExecutionStep['status'] =
              s.status === 'done' || s.status === 'completed'
                ? 'done'
                : s.status === 'cancelled'
                  ? 'cancelled'
                  : 'failed';
            return {
              id: s.id || `history-step-${idx}`,
              step: idx + 1,
              title: s.title || s.action || `Step ${idx + 1}`,
              detail: s.detail || '',
              status: s.status === 'running' && s.action === 'ask_data_stage' ? 'failed' : historyStatus,
              action: s.kind === 'final_response' ? 'final_response' : s.action,
              actionInput: s.action_input || undefined,
              errorType: s.error_type || undefined,
              errorMessage: s.error_message || undefined,
              retryResolved: Boolean(s.retry_resolved),
              askDataCallId: s.ask_data_call_id || undefined,
              askDataReused: Boolean(s.ask_data_reused),
              parentId: s.parent_id || undefined,
              stage: s.stage || undefined,
              scope: s.scope || undefined,
              taskId: s.task_id || undefined,
              startedAt: s.started_at || undefined,
              endedAt: s.ended_at || undefined,
              durationMs: typeof s.duration_ms === 'number' ? s.duration_ms : undefined,
              result: s.result || undefined,
              error: s.error || undefined,
              scene: s.scene || undefined,
              todoMeta: s.todo_meta || undefined,
            };
          });
          if (restoredTaskPlan.length > 0) {
            for (let index = steps.length - 1; index >= 0; index -= 1) {
              if (steps[index].action === 'todowrite' || steps[index].title?.startsWith('TODO::')) {
                steps[index] = {
                  ...steps[index],
                  title: `TODO::${restoredTodoMeta.state}:${restoredTodoMeta.done}/${restoredTodoMeta.total}`,
                  todoMeta: restoredTodoMeta,
                };
                break;
              }
            }
          }

          const outputs: Record<string, ExecutionOutput[]> = {};
          const stepThoughts: Record<string, string> = {};

          historyPayloadSteps.forEach((s: any, idx: number) => {
            const stepId = s.id || `history-step-${idx}`;
            if (Array.isArray(s.outputs)) {
              outputs[stepId] = s.outputs.map((o: any) => ({
                output_type: o.output_type || 'text',
                content: o.content,
              }));
            }
            if ((s.action === 'code_interpreter' || s.action === 'shell_interpreter') && s.action_input) {
              const existingOutputs = outputs[stepId] || [];
              const hasCode = existingOutputs.some((o: ExecutionOutput) => o.output_type === 'code');
              if (!hasCode) {
                try {
                  const input = typeof s.action_input === 'string' ? JSON.parse(s.action_input) : s.action_input;
                  if (input && input.code) {
                    outputs[stepId] = [{ output_type: 'code', content: input.code }, ...existingOutputs];
                  }
                } catch {
                  /* ignore */
                }
              }
            }
            const historyThought = s.kind === 'final_response' ? s.thought : undefined;
            if (historyThought) {
              let thoughtText = '';
              if (typeof historyThought === 'string') {
                thoughtText = historyThought;
              } else if (typeof historyThought === 'object') {
                const todoValue = (historyThought as Record<string, unknown>).TODO;
                if (typeof todoValue === 'string') {
                  thoughtText = todoValue;
                } else {
                  try {
                    thoughtText = JSON.stringify(historyThought);
                  } catch {
                    thoughtText = String(historyThought);
                  }
                }
              }
              const parent = steps.find(step => step.id === stepId && step.action === 'final_response');
              if (parent && thoughtText) {
                const thoughtStepId = `${stepId}-thought`;
                const parentIndex = steps.findIndex(step => step.id === stepId);
                steps.splice(parentIndex + 1, 0, {
                  id: thoughtStepId,
                  step: parent.step + 1,
                  title: t('thinking_process'),
                  detail: t('click_to_view_thinking'),
                  status: 'done',
                  action: 'final_response_thought',
                  parentId: stepId,
                });
                const numberedSteps = steps.map((step, stepIndex) => ({ ...step, step: stepIndex + 1 }));
                steps.splice(0, steps.length, ...numberedSteps);
                outputs[thoughtStepId] = [{ output_type: 'markdown', content: thoughtText }];
              }
            }
          });

          newExecutionMap[viewId] = {
            steps,
            outputs,
            activeStepId: steps.length > 0 ? steps[steps.length - 1].id : null,
            collapsed: false,
            stepThoughts,
          };

          const finalContent = cleanFinalContent(payload.final_content || '');

          const restoredArtifacts = buildArtifactsFromExecution(viewId, { steps, outputs }, finalContent, null);
          allArtifacts.push(...restoredArtifacts);

          // Detect skill creation from restored execution
          const isSkillPackageStep = (s: ExecutionStep) => {
            if (s.action !== 'shell_interpreter') return false;
            const detailHas = s.detail?.includes('package_skill') || s.detail?.includes('init_skill');
            const inputHas = s.actionInput?.includes('package_skill') || s.actionInput?.includes('init_skill');
            const outputTexts = (outputs[s.id] || []).map(o => String(o.content)).join(' ');
            const outputHas =
              outputTexts.includes('package_skill') ||
              outputTexts.includes('init_skill') ||
              outputTexts.includes('Successfully packaged');
            return detailHas || inputHas || outputHas;
          };
          const skillStep = steps.find(isSkillPackageStep);
          if (skillStep) {
            const allText = [
              skillStep.actionInput || '',
              skillStep.detail || '',
              ...(outputs[skillStep.id] || []).map(o => String(o.content)),
            ].join(' ');
            const skillName = extractCreatedSkillName(allText);
            if (skillName) {
              restoredSkillNames[viewId] = skillName;
            }
          }

          newMessages.push({
            id: viewId,
            role: 'view',
            context: finalContent,
            order: msg.order,
            thinking: false,
            taskPlan: restoredTaskPlan.length > 0 ? restoredTaskPlan : undefined,
            runStatus: normalizeReactRunStatus(payload.status),
            terminationReason: typeof payload.termination_reason === 'string' ? payload.termination_reason : undefined,
            errorMessage: typeof payload.error_message === 'string' ? payload.error_message : undefined,
          });
        } else {
          newMessages.push({
            id: viewId,
            role: 'view',
            context: msg.context || '',
            order: msg.order,
            thinking: false,
          });
        }
      }
    });

    const lastMessage = newMessages[newMessages.length - 1];
    const hasPendingAssistantReply = lastMessage?.role === 'human';
    if (hasPendingAssistantReply) {
      const viewId = generateUUID();
      newMessages.push({
        id: viewId,
        role: 'view',
        context: '',
        order: lastMessage.order,
        thinking: true,
        runStatus: 'running',
      });
      newExecutionMap[viewId] = {
        steps: [],
        outputs: {},
        activeStepId: null,
        collapsed: false,
        stepThoughts: {},
      };
    }

    setMessages(newMessages);
    setExecutionMap(newExecutionMap);
    setArtifacts(allArtifacts);
    setLoading(hasPendingAssistantReply);
    if (Object.keys(restoredSkillNames).length > 0) {
      setCreatedSkillNames(prev => ({ ...prev, ...restoredSkillNames }));
    }

    const lastView = [...newMessages].reverse().find(m => m.role === 'view');
    if (lastView?.id) {
      setActiveMessageId(lastView.id);
      setActiveViewMsgId(lastView.id);
      if (lastView.thinking || lastView.runStatus === 'running') {
        setStreamingSummary('');
        setSummaryComplete(false);
      } else {
        setStreamingSummary(lastView.context || '');
        setSummaryComplete(true);
      }
    }
  };

  const loadConversation = async (convUid: string) => {
    const requestSeq = historyLoadSeqRef.current + 1;
    historyLoadSeqRef.current = requestSeq;
    const cachedSurface = runManager.getSurface<ConversationSurfaceSnapshot>(convUid);
    const hasConversationRun = runManager.hasConversationRun(convUid);
    setHistoryLoading(true);
    setConversationId(convUid);
    resetConversationSurface();
    try {
      if (cachedSurface && hasConversationRun) {
        restoreSurface(cachedSurface);
        return;
      }
      const res: any = await axios.get(`/api/v1/chat/dialogue/messages/history?con_uid=${convUid}`);
      if (historyLoadSeqRef.current !== requestSeq) return;
      let msgList: any[] | null = null;
      if (res?.success && Array.isArray(res.data)) {
        msgList = res.data;
      } else if (Array.isArray(res?.data?.data)) {
        msgList = res.data.data;
      } else if (Array.isArray(res?.data)) {
        msgList = res.data;
      } else if (Array.isArray(res)) {
        msgList = res;
      }
      runManager.deleteSurface(convUid);
      runManager.discardCompletedRuns(convUid);
      restoreFromHistory(
        (msgList || []).map((m: any) => ({
          role: m.role,
          context: m.context,
          order: m.order,
          model_name: m.model_name,
        })),
      );
    } catch (e) {
      if (historyLoadSeqRef.current !== requestSeq) return;
      if (cachedSurface) {
        restoreSurface(cachedSurface);
        message.warning('历史消息加载失败，已恢复当前会话缓存。');
        return;
      }
      console.error('Failed to load conversation', e);
      message.error('加载历史对话失败');
    } finally {
      if (historyLoadSeqRef.current === requestSeq) {
        setHistoryLoading(false);
      }
    }
  };

  const hasRestoredPendingRun = useMemo(
    () => messages.some(msg => msg.role === 'view' && msg.thinking && msg.runStatus === 'running'),
    [messages],
  );

  useEffect(() => {
    if (!conversationId || !hasRestoredPendingRun || activeRunRef.current) return;
    const timer = window.setInterval(() => {
      if (!runManager.findByConversation(conversationId)) {
        void loadConversation(conversationId);
      }
    }, 4000);
    return () => window.clearInterval(timer);
    // loadConversation is intentionally omitted: it is recreated each render and
    // the polling target is fully determined by conversationId.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [conversationId, hasRestoredPendingRun, runManager]);

  const _QuickAction = ({ icon, text, onClick }: { icon: any; text: string; onClick?: () => void }) => (
    <div
      onClick={onClick}
      className='flex items-center gap-2 px-4 py-2 bg-white dark:bg-[#2c2d31] border border-gray-200 dark:border-gray-700 rounded-full cursor-pointer hover:bg-gray-50 dark:hover:bg-[#35363a] transition-colors text-sm text-gray-600 dark:text-gray-300 shadow-sm'
    >
      {icon}
      <span>{text}</span>
    </div>
  );

  const removeUploadedFile = (file: File) => {
    const nextFiles = uploadedFilesRef.current.filter(item => item !== file);
    uploadedFilesRef.current = nextFiles;
    setUploadedFiles(nextFiles);
    setUploadedFilePath(null);
    setFilePreview(null);
  };

  const uploadProps: any = {
    name: 'file',
    multiple: true,
    showUploadList: false,
    beforeUpload: (file: any) => {
      if (file.size > MAX_CHAT_UPLOAD_FILE_SIZE_BYTES) {
        message.error('单个文件不能超过 30 MB');
        return Upload.LIST_IGNORE;
      }
      if (uploadedFilesRef.current.length >= MAX_CHAT_UPLOAD_FILES) {
        message.error('每条消息最多上传 5 个文件');
        return Upload.LIST_IGNORE;
      }
      const nextFiles = [...uploadedFilesRef.current, file as File];
      uploadedFilesRef.current = nextFiles;
      setUploadedFiles(nextFiles);
      message.success(`${file.name} attached successfully`);
      return false; // Prevent auto upload, we just want to select it
    },
  };

  return (
    <ConfigProvider
      theme={{
        token: {
          colorPrimary: isSlateStyle(interfaceStyle)
            ? '#5B8FD9'
            : isSlateLightStyle(interfaceStyle)
              ? '#3E73C4'
              : '#000000',
        },
      }}
    >
      <div className='dataman-chat-home flex h-full w-full bg-[#f7f7f9] dark:bg-[#0f1012] text-[#1a1b1e] dark:text-gray-200 font-sans overflow-hidden'>
        {/* Main Content */}
        <div className='industrial-canvas flex-1 flex flex-col relative overflow-hidden bg-white dark:bg-[#111217]'>
          {/* From Task Banner - shown when navigating from a scheduled task */}
          {router.query.from_task && <FromTaskBanner taskId={router.query.from_task as string} />}

          {/* Chat Messages or Hero Section */}
          {/* When from_task mode and loading history, show loading spinner instead of Hero */}
          {historyLoading && messages.length === 0 ? (
            <div className='flex-1 flex items-center justify-center'>
              <Spin size='large' tip='加载对话历史...' />
            </div>
          ) : messages.length > 0 ? (
            <div
              ref={workspaceRef}
              className={`dashboard-chat-workspace flex-1 flex overflow-hidden ${isRightPanelResizing ? 'dashboard-chat-panel-resizing' : ''}`}
            >
              <div
                className={`dashboard-chat-primary-panel ${rightPanelCollapsed ? 'dashboard-chat-panel-collapsed flex-1 max-w-[800px] border-r-0' : 'dashboard-chat-panel-open flex-[2] min-w-0 border-r border-gray-200/80 dark:border-gray-800'} flex flex-col overflow-hidden bg-white dark:bg-[#111217] relative`}
              >
                <div className='slate-chat-scroll flex-1 min-h-0 overflow-y-auto'>
                  <div className='slate-chat-scroll-inner'>
                    {rounds.map((round, roundIndex) => {
                      const isLastRound = roundIndex === rounds.length - 1;
                      const isSelected = round.viewMsg?.id === selectedViewMsgId;

                      const execution = round.viewMsg?.id ? executionMap[round.viewMsg.id] : undefined;
                      const {
                        sections,
                        activeStep: _activeStep,
                        outputs: _outputs,
                        stepThoughts,
                      } = convertToManusFormat(execution, round.humanMsg?.context, t, askDataSceneNameById);
                      const isWorking =
                        (isLastRound &&
                          (round.viewMsg?.thinking || execution?.steps.some(s => s.status === 'running'))) ||
                        false;

                      const roundAssistantText = isLastRound
                        ? streamingSummary || round.viewMsg?.context || undefined
                        : round.viewMsg?.context || undefined;

                      return (
                        <div key={round.viewMsg?.id || round.humanMsg?.id || `round-${roundIndex}`}>
                          <ManusLeftPanel
                            sections={sections}
                            showStandaloneAnswer={isWorkbenchStyle(interfaceStyle)}
                            activeStepId={isSelected ? selectedStepId || execution?.activeStepId : undefined}
                            onStepClick={(stepId, _sectionId) => {
                              if (round.viewMsg?.id) {
                                setActiveViewMsgId(round.viewMsg.id);
                                setSelectedStepId(stepId);
                                setRightPanelCollapsed(false);
                                setRightPanelView('execution');
                                setExecutionMap(prev => ({
                                  ...prev,
                                  [round.viewMsg!.id!]: {
                                    ...prev[round.viewMsg!.id!],
                                    activeStepId: stepId,
                                  },
                                }));
                              }
                            }}
                            isWorking={isWorking}
                            userQuery={round.humanMsg?.context}
                            attachedFile={round.humanMsg?.attachedFile}
                            attachedFiles={round.humanMsg?.attachedFiles}
                            attachedKnowledge={round.humanMsg?.attachedKnowledge}
                            attachedSkill={round.humanMsg?.attachedSkill}
                            attachedScenes={round.humanMsg?.attachedScenes}
                            attachedDb={round.humanMsg?.attachedDb}
                            taskPlan={round.viewMsg?.taskPlan}
                            runStatus={round.viewMsg?.runStatus}
                            terminationReason={round.viewMsg?.terminationReason}
                            errorMessage={round.viewMsg?.errorMessage}
                            attachedConnectors={round.humanMsg?.attachedConnectors}
                            assistantText={roundAssistantText}
                            stepThoughts={stepThoughts}
                            artifacts={artifacts.filter(a => a.messageId === round.viewMsg?.id)}
                            onArtifactClick={artifact => {
                              if (round.viewMsg?.id) setActiveViewMsgId(round.viewMsg.id);
                              setRightPanelCollapsed(false);
                              if (artifact.type === 'html') {
                                setPreviewArtifact(artifact as Artifact);
                                setRightPanelView('html-preview');
                              } else if (artifact.type === 'code' && artifact.stepId) {
                                setSelectedStepId(artifact.stepId);
                                setRightPanelView('execution');
                                if (round.viewMsg?.id && execution) {
                                  setExecutionMap(prev => ({
                                    ...prev,
                                    [round.viewMsg!.id!]: {
                                      ...prev[round.viewMsg!.id!],
                                      activeStepId: artifact.stepId!,
                                    },
                                  }));
                                }
                              } else if (artifact.type === 'file') {
                                const artifactFilePath =
                                  artifact.filePath || artifact.content?.file_path || artifact.content?.path || '';
                                // Image & CSV file artifacts: preview in right panel instead of forced download
                                if (/\.(png|jpg|jpeg|gif|webp|svg|bmp)$/i.test(artifact.name)) {
                                  setPreviewArtifact(artifact as Artifact);
                                  setRightPanelView('image-preview');
                                } else if (/\.csv$/i.test(artifact.name) || /\.csv$/i.test(artifactFilePath)) {
                                  setPreviewArtifact(artifact as Artifact);
                                  setRightPanelView('csv-preview');
                                } else {
                                  downloadArtifact(artifact as Artifact);
                                }
                              } else if (artifact.type === 'image') {
                                setPreviewArtifact(artifact as Artifact);
                                setRightPanelView('image-preview');
                              }
                            }}
                            onArtifactDownload={artifact => downloadArtifact(artifact as Artifact)}
                            onViewAllFiles={() => {
                              if (round.viewMsg?.id) setActiveViewMsgId(round.viewMsg.id);
                              setRightPanelCollapsed(false);
                              setRightPanelView('files');
                            }}
                            isCollapsed={false}
                            createdSkillName={createdSkillNames[round.viewMsg?.id || '']}
                            onSkillCardClick={_skillName => {
                              if (round.viewMsg?.id) setActiveViewMsgId(round.viewMsg.id);
                              setRightPanelCollapsed(false);
                              setRightPanelView('skill-preview');
                              // Find the package_skill step and select it so right panel shows SkillCardRenderer
                              if (execution) {
                                const skillStep = execution.steps.find((s: ExecutionStep) => {
                                  if (s.action !== 'shell_interpreter') return false;
                                  const detailHas =
                                    s.detail?.includes('package_skill') || s.detail?.includes('init_skill');
                                  const inputHas =
                                    s.actionInput?.includes('package_skill') || s.actionInput?.includes('init_skill');
                                  const outputTexts = (execution.outputs[s.id] || [])
                                    .map(o => String(o.content))
                                    .join(' ');
                                  const outputHas =
                                    outputTexts.includes('package_skill') ||
                                    outputTexts.includes('init_skill') ||
                                    outputTexts.includes('Successfully packaged');
                                  return detailHas || inputHas || outputHas;
                                });
                                if (skillStep) {
                                  setSelectedStepId(skillStep.id);
                                  setExecutionMap(prev => ({
                                    ...prev,
                                    [round.viewMsg!.id!]: { ...prev[round.viewMsg!.id!], activeStepId: skillStep.id },
                                  }));
                                }
                              }
                            }}
                            onSkillDownload={async skillName => {
                              try {
                                const base = process.env.API_BASE_URL || '';
                                const res = await fetch(
                                  `${base}/api/v1/agent/skills/download?skill_name=${encodeURIComponent(skillName)}`,
                                );
                                if (!res.ok) throw new Error('Download failed');
                                const blob = await res.blob();
                                const url = URL.createObjectURL(blob);
                                const a = document.createElement('a');
                                a.href = url;
                                a.download = `${skillName}.zip`;
                                document.body.appendChild(a);
                                a.click();
                                document.body.removeChild(a);
                                URL.revokeObjectURL(url);
                              } catch {
                                // Download failed silently
                              }
                            }}
                          />
                        </div>
                      );
                    })}
                  </div>
                </div>

                {/* Input Area at Bottom for Chat Mode - Hidden in read-only task replay mode */}
                {!router.query.from_task && (
                  <div className='chat-composer-region bg-white dark:bg-[#111217] p-4 md:p-6'>
                    <div className='max-w-[720px] mx-auto'>
                      {/* Uploaded File Tags */}
                      {uploadedFiles.length > 0 && (
                        <div className='flex flex-wrap gap-2 mb-2'>
                          {uploadedFiles.map((file, index) => (
                            <Tag
                              key={`${file.name}-${file.size}-${index}`}
                              closable
                              onClose={() => removeUploadedFile(file)}
                              className='flex items-center gap-1 bg-green-50 border-green-200 text-green-700 px-3 py-1 rounded-full'
                            >
                              <FileExcelOutlined /> <span className='font-medium ml-1'>{file.name}</span>
                            </Tag>
                          ))}
                        </div>
                      )}

                      {/* Human-in-the-loop Question Dock */}
                      {pendingQuestion && (
                        <div className='mb-3 w-full'>
                          <QuestionDock
                            request={{
                              request_id: pendingQuestion.request_id,
                              conv_id: pendingQuestion.conv_id,
                              questions: pendingQuestion.questions,
                            }}
                            onReply={replyQuestion}
                            onReject={rejectQuestion}
                          />
                        </div>
                      )}

                      {/* Outer Frame - Floating Effect */}
                      <div className='slate-composer-frame rounded-2xl w-full relative transition-all duration-300 shadow-[0_12px_32px_rgba(0,0,0,0.1),0_4px_12px_rgba(0,0,0,0.06)] hover:shadow-[0_20px_48px_rgba(0,0,0,0.16),0_8px_24px_rgba(0,0,0,0.08)] dark:shadow-[0_12px_32px_rgba(0,0,0,0.4)] dark:hover:shadow-[0_20px_48px_rgba(0,0,0,0.5)]'>
                        {/* White Inner Box - Clean Glass Card */}
                        <div className='slate-composer-shell bg-white/95 backdrop-blur-md dark:bg-[#1e1f24]/95 rounded-2xl border border-gray-100 dark:border-[#33353b] shadow-[inset_0_1px_0_rgba(255,255,255,1)] dark:shadow-[inset_0_1px_0_rgba(255,255,255,0.05)] p-3 px-4'>
                          {taskPlan.length > 0 && (
                            <div className='mb-3'>
                              <TaskPlanCard tasks={taskPlan} embedded />
                            </div>
                          )}
                          <SelectedSceneTags
                            scenes={selectedScenes}
                            onRemove={handleRemoveScene}
                            onToggle={handleToggleScene}
                          />
                          <Input.TextArea
                            ref={chatInputRef}
                            value={query}
                            onChange={e => {
                              const newValue = e.target.value;
                              setQuery(newValue);
                              if (newValue === '/' && !isSkillPanelOpen && !selectedSkill) {
                                setIsSkillPanelOpen(true);
                              }
                            }}
                            onPressEnter={e => {
                              if (!e.shiftKey) {
                                e.preventDefault();
                                if (!loading) handleStart();
                              }
                            }}
                            placeholder={
                              selectedScenes.length === 1
                                ? `向「${selectedScenes[0].name || selectedScenes[0].scene_id}」提问，例如按时间、部门或指标统计...`
                                : selectedScenes.length > 1
                                  ? `在已挂载的 ${selectedScenes.length} 个查数场景中联合提问...`
                                  : t('ask_data_question') || 'Ask a question, upload a CSV, or generate a report...'
                            }
                            autoSize={{ minRows: 2, maxRows: 6 }}
                            className='flex-1 resize-none !border-none !shadow-none !bg-transparent px-0 py-2'
                            style={{ backgroundColor: 'transparent' }}
                          />

                          {/* Toolbar Row */}
                          <div className='flex items-center justify-between mt-1'>
                            <div className='flex items-center gap-3'>
                              {/* Add Button */}
                              <Dropdown
                                menu={{
                                  items: [
                                    {
                                      key: 'upload',
                                      label: (
                                        <Upload {...uploadProps}>
                                          <div className='w-full'>Upload File</div>
                                        </Upload>
                                      ),
                                      icon: <UploadOutlined />,
                                    },
                                  ],
                                }}
                                trigger={['click']}
                              >
                                <Tooltip title={t('add_context')}>
                                  <Button
                                    type='text'
                                    shape='circle'
                                    size='small'
                                    icon={<PlusOutlined />}
                                    className='slate-composer-action-btn flex items-center justify-center text-gray-500 hover:text-violet-600 bg-gradient-to-b from-white to-gray-50 dark:from-[#2a2b2f] dark:to-[#1e1f24] dark:text-gray-300 border border-gray-200/80 dark:border-white/10 shadow-[0_1px_2px_rgba(0,0,0,0.05),inset_0_1px_0_rgba(255,255,255,1)] dark:shadow-[0_1px_2px_rgba(0,0,0,0.2),inset_0_1px_0_rgba(255,255,255,0.05)] hover:-translate-y-[0.5px] hover:shadow-[0_2px_4px_rgba(0,0,0,0.06),inset_0_1px_0_rgba(255,255,255,1)] dark:hover:border-white/20 transition-all flex-shrink-0'
                                  />
                                </Tooltip>
                              </Dropdown>

                              {/* Skill Selector Button with Badge */}
                              <Popover
                                trigger='click'
                                placement='topLeft'
                                open={isSkillPanelOpen}
                                onOpenChange={setIsSkillPanelOpen}
                                overlayClassName='manus-skill-menu'
                                overlayInnerStyle={{ padding: 0, borderRadius: 12 }}
                                content={
                                  <div className='w-[320px] bg-white dark:bg-[#2c2d31] rounded-xl shadow-xl overflow-hidden'>
                                    <div className='p-3 border-b border-gray-100 dark:border-gray-700'>
                                      <Input
                                        placeholder={t('search_skill')}
                                        prefix={<SearchOutlined className='text-gray-400' />}
                                        value={skillSearchQuery}
                                        onChange={e => setSkillSearchQuery(e.target.value)}
                                        className='rounded-lg'
                                        allowClear
                                        size='small'
                                      />
                                    </div>
                                    <div className='max-h-[300px] overflow-y-auto'>
                                      {(skillsList || [])
                                        .filter(
                                          skill =>
                                            !skillSearchQuery ||
                                            skill.name.toLowerCase().includes(skillSearchQuery.toLowerCase()) ||
                                            skill.description.toLowerCase().includes(skillSearchQuery.toLowerCase()),
                                        )
                                        .map(skill => (
                                          <div
                                            key={skill.id}
                                            onClick={() => {
                                              if (selectedSkill?.id === skill.id) {
                                                setSelectedSkill(null);
                                                setQuery('');
                                              } else {
                                                setSelectedSkill(skill);
                                                setQuery(`/${skill.name} `);
                                              }
                                              setIsSkillPanelOpen(false);
                                              setSkillSearchQuery('');
                                            }}
                                            className={`flex items-start gap-3 px-3 py-2.5 cursor-pointer transition-all hover:bg-gray-50 dark:hover:bg-gray-800 ${
                                              selectedSkill?.id === skill.id ? 'bg-purple-50 dark:bg-purple-900/20' : ''
                                            }`}
                                          >
                                            <div className='flex-shrink-0 w-7 h-7 rounded-lg bg-gradient-to-br from-purple-500 to-blue-500 flex items-center justify-center text-white text-xs'>
                                              {skill.icon || <ThunderboltOutlined />}
                                            </div>
                                            <div className='flex-1 min-w-0'>
                                              <div className='flex items-center gap-2'>
                                                <span className='font-medium text-sm text-gray-800 dark:text-gray-200'>
                                                  {skill.name}
                                                </span>
                                                <span
                                                  className={`text-[10px] px-1.5 py-0.5 rounded ${
                                                    skill.type === 'official'
                                                      ? 'bg-blue-100 text-blue-600 dark:bg-blue-900/30 dark:text-blue-400'
                                                      : 'bg-gray-100 text-gray-500 dark:bg-gray-700 dark:text-gray-400'
                                                  }`}
                                                >
                                                  {skill.type === 'official'
                                                    ? t('picker_skill_official')
                                                    : t('picker_skill_personal')}
                                                </span>
                                              </div>
                                              <p className='text-xs text-gray-500 dark:text-gray-400 mt-0.5 line-clamp-2'>
                                                {skill.description}
                                              </p>
                                            </div>
                                            {selectedSkill?.id === skill.id && (
                                              <CheckCircleFilled className='text-purple-500 flex-shrink-0 text-sm' />
                                            )}
                                          </div>
                                        ))}
                                      {(skillsList || []).filter(
                                        skill =>
                                          !skillSearchQuery ||
                                          skill.name.toLowerCase().includes(skillSearchQuery.toLowerCase()) ||
                                          skill.description.toLowerCase().includes(skillSearchQuery.toLowerCase()),
                                      ).length === 0 && (
                                        <div className='text-center py-8 text-gray-400'>
                                          <ThunderboltOutlined className='text-2xl mb-2 opacity-50' />
                                          <div className='text-xs'>
                                            {skillSearchQuery ? t('picker_skill_no_match') : t('picker_skill_empty')}
                                          </div>
                                        </div>
                                      )}
                                    </div>
                                    <div className='border-t border-gray-100 dark:border-gray-700 px-3 py-2 flex items-center justify-end bg-gray-50/50 dark:bg-gray-900/50'>
                                      <span className='text-[10px] text-gray-400'>
                                        {t('picker_skill_count', { count: (skillsList || []).length })}
                                      </span>
                                    </div>
                                  </div>
                                }
                              >
                                <Tooltip
                                  title={
                                    selectedSkill
                                      ? t('skill_selected', { name: selectedSkill.name })
                                      : t('select_skill')
                                  }
                                >
                                  <Button
                                    type='text'
                                    shape='circle'
                                    size='small'
                                    className={`slate-skill-btn relative flex items-center justify-center flex-shrink-0 transition-all ${
                                      selectedSkill
                                        ? 'slate-skill-btn-active bg-gradient-to-br from-[#a78bfa] to-[#7c3aed] text-white border border-transparent shadow-[0_2px_4px_rgba(139,92,246,0.3),inset_0_1px_0_rgba(255,255,255,0.3)] hover:-translate-y-[0.5px] hover:shadow-[0_4px_8px_rgba(139,92,246,0.4),inset_0_1px_0_rgba(255,255,255,0.3)]'
                                        : 'text-gray-500 hover:text-violet-600 bg-gradient-to-b from-white to-gray-50 dark:from-[#2a2b2f] dark:to-[#1e1f24] dark:text-gray-300 border border-gray-200/80 dark:border-white/10 shadow-[0_1px_2px_rgba(0,0,0,0.05),inset_0_1px_0_rgba(255,255,255,1)] dark:shadow-[0_1px_2px_rgba(0,0,0,0.2),inset_0_1px_0_rgba(255,255,255,0.05)] hover:-translate-y-[0.5px] hover:shadow-[0_2px_4px_rgba(0,0,0,0.06),inset_0_1px_0_rgba(255,255,255,1)] dark:hover:border-white/20'
                                    }`}
                                  >
                                    <div className='relative'>
                                      <ThunderboltOutlined className={selectedSkill ? 'text-white' : ''} />
                                      {selectedSkill && (
                                        <span className='absolute -top-1.5 -right-1.5 bg-white text-[#7c3aed] text-[8px] rounded-full w-3.5 h-3.5 flex items-center justify-center font-bold shadow-sm ring-1 ring-[#7c3aed]/30'>
                                          1
                                        </span>
                                      )}
                                    </div>
                                  </Button>
                                </Tooltip>
                              </Popover>

                              <ScenePickerToolbarButton
                                scenesCount={availableScenes.length}
                                selectedScenes={selectedScenes}
                                onClick={() => setIsSceneDrawerOpen(true)}
                              />

                              {/* Separator dot */}
                              <div className='w-px h-4 bg-gray-200 dark:bg-gray-700 mx-0.5' />

                              {/* Model Selector with premium styling */}
                              <div className='model-selector-premium'>
                                <ModelSelector onChange={val => setModel(val)} />
                              </div>
                              <style
                                dangerouslySetInnerHTML={{
                                  __html: `
                                  .model-selector-premium .ant-select { border-radius: 8px !important; border: none !important; }
                                  .model-selector-premium .ant-select-selector { background: linear-gradient(180deg, #ffffff 0%, #f9fafb 100%) !important; border: 1px solid rgba(0,0,0,0.12) !important; box-shadow: 0 1px 2px rgba(0,0,0,0.05), inset 0 1px 0 rgba(255,255,255,1) !important; border-radius: 8px !important; transition: all 0.2s ease !important; padding: 0 8px !important; }
                                  .dark .model-selector-premium .ant-select-selector { background: linear-gradient(180deg, #2a2b2f 0%, #1e1f24 100%) !important; border: 1px solid rgba(255,255,255,0.1) !important; box-shadow: 0 1px 2px rgba(0,0,0,0.2), inset 0 1px 0 rgba(255,255,255,0.05) !important; }
                                  .model-selector-premium .ant-select:hover .ant-select-selector { border-color: rgba(0,0,0,0.2) !important; box-shadow: 0 2px 4px rgba(0,0,0,0.06), inset 0 1px 0 rgba(255,255,255,1) !important; transform: translateY(-0.5px); }
                                  .dark .model-selector-premium .ant-select:hover .ant-select-selector { border-color: rgba(255,255,255,0.15) !important; }
                                  .model-selector-premium .ant-select-focused .ant-select-selector { border-color: #a78bfa !important; box-shadow: 0 0 0 2px rgba(167,139,250,0.15), inset 0 1px 0 rgba(255,255,255,1) !important; }
                                  .dark .model-selector-premium .ant-select-focused .ant-select-selector { box-shadow: 0 0 0 2px rgba(167,139,250,0.2), inset 0 1px 0 rgba(255,255,255,0.05) !important; }
                                  
                                  /* Global Dropdown Item Styles for Model Selectors */
                                  .ant-select-dropdown .ant-select-item-option-selected { background-color: #f1f5f9 !important; color: #0f172a !important; font-weight: 500 !important; }
                                  .ant-select-dropdown .ant-select-item-option-active:not(.ant-select-item-option-selected) { background-color: #f8fafc !important; }
                                  .dark .ant-select-dropdown .ant-select-item-option-selected { background-color: rgba(255,255,255,0.08) !important; color: #e2e8f0 !important; }
                                  .dark .ant-select-dropdown .ant-select-item-option-active:not(.ant-select-item-option-selected) { background-color: rgba(255,255,255,0.04) !important; }
                                `,
                                }}
                              />
                            </div>

                            <div className='flex items-center gap-2.5'>
                              <ContextUsageBar
                                used={contextStatus.used_tokens}
                                budget={contextStatus.max_tokens}
                                ratio={contextStatus.usage_percent / 100}
                                state={contextStatus.state}
                                compactLayer={contextStatus.layer}
                                variant='compact'
                                className='mr-0.5'
                              />

                              {/* Send Button with blue gradient + gloss animation */}
                              <Button
                                type='primary'
                                shape='circle'
                                icon={loading ? <StopOutlined /> : <ArrowUpOutlined />}
                                onClick={() => (loading ? handleCancelRun() : handleStart())}
                                disabled={!loading && !query.trim() && uploadedFiles.length === 0}
                                className={`dashboard-chat-send-button group/send relative overflow-hidden border-none shadow-lg flex-shrink-0 h-9 w-9 transition-all duration-200 ${
                                  loading
                                    ? 'slate-send-loading bg-gradient-to-br from-[#ef4444] to-[#dc2626] hover:shadow-red-300/40 hover:shadow-xl hover:scale-105'
                                    : query.trim() || uploadedFiles.length > 0
                                      ? 'slate-send-ready bg-gradient-to-br from-[#3b82f6] to-[#2563eb] hover:shadow-blue-300/40 hover:shadow-xl hover:scale-105'
                                      : 'slate-send-disabled bg-gray-200 text-gray-400'
                                }`}
                                style={
                                  loading
                                    ? { background: 'linear-gradient(135deg, #ef4444, #dc2626)' }
                                    : query.trim() || uploadedFiles.length > 0
                                      ? { background: 'linear-gradient(135deg, #3b82f6, #2563eb)' }
                                      : undefined
                                }
                              >
                                {(loading || query.trim() || uploadedFiles.length > 0) && (
                                  <span
                                    className='slate-send-gloss absolute inset-0 opacity-0 group-hover/send:opacity-100 transition-opacity duration-300 pointer-events-none'
                                    style={{
                                      background:
                                        'linear-gradient(105deg, transparent 40%, rgba(255,255,255,0.25) 45%, rgba(255,255,255,0.35) 50%, rgba(255,255,255,0.25) 55%, transparent 60%)',
                                      animation: 'glossSweepChat 1.8s ease-in-out infinite',
                                    }}
                                  />
                                )}
                              </Button>
                            </div>
                            <style
                              dangerouslySetInnerHTML={{
                                __html: `@keyframes glossSweepChat { 0% { transform: translateX(-100%); } 100% { transform: translateX(100%); } }`,
                              }}
                            />
                          </div>
                        </div>
                      </div>
                    </div>
                  </div>
                )}
              </div>
              {/* Panel toggle handle — placed between panels to avoid overflow clipping */}
              <div className='dashboard-chat-panel-divider relative z-20 flex-shrink-0'>
                <div
                  className='dashboard-chat-panel-resize-handle'
                  role='separator'
                  aria-label='调整右侧面板宽度'
                  aria-orientation='vertical'
                  aria-valuemin={Math.min(MIN_RIGHT_PANEL_WIDTH, rightPanelMaxWidth)}
                  aria-valuemax={rightPanelMaxWidth}
                  aria-valuenow={effectiveRightPanelWidth}
                  aria-hidden={rightPanelCollapsed}
                  tabIndex={rightPanelCollapsed ? -1 : 0}
                  onPointerDown={event => {
                    if (rightPanelCollapsed || event.button !== 0) return;
                    event.preventDefault();
                    resizePointerIdRef.current = event.pointerId;
                    setIsRightPanelResizing(true);
                  }}
                  onKeyDown={handlePanelResizeKeyDown}
                />
                <Tooltip title={rightPanelCollapsed ? t('expand_panel') : t('collapse_panel')} placement='left'>
                  <button
                    onClick={() => setRightPanelCollapsed(prev => !prev)}
                    className='dashboard-chat-panel-toggle absolute top-1/2 -translate-y-1/2 -translate-x-1/2 w-4 h-8 flex items-center justify-center bg-white dark:bg-[#1a1b1e] border border-gray-200 dark:border-gray-700 rounded-full shadow-sm hover:bg-gray-100 dark:hover:bg-gray-800 hover:w-5 hover:shadow-md transition-all duration-200 text-gray-400 hover:text-gray-600 dark:hover:text-gray-300'
                  >
                    {rightPanelCollapsed ? (
                      <LeftOutlined style={{ fontSize: 10 }} />
                    ) : (
                      <RightOutlined style={{ fontSize: 10 }} />
                    )}
                  </button>
                </Tooltip>
              </div>
              <div
                ref={rightPanelRef}
                style={rightPanelWidthStyle}
                className={`dashboard-chat-context-panel ${rightPanelCollapsed ? 'w-0 min-w-0 overflow-hidden opacity-0 invisible' : 'dashboard-chat-panel-open min-w-0 overflow-hidden'} bg-[#f8f8fb] dark:bg-[#0f1114] flex flex-col`}
              >
                {(() => {
                  const activeViewMsg = messages.find(m => m.id === selectedViewMsgId && m.role === 'view');
                  const rawExecution = activeViewMsg?.id ? executionMap[activeViewMsg.id] : undefined;
                  // Respect user's manual step selection for the right panel
                  const execution =
                    rawExecution && selectedStepId ? { ...rawExecution, activeStepId: selectedStepId } : rawExecution;
                  const {
                    activeStep,
                    outputs,
                    stepThoughts: _stepThoughts,
                  } = convertToManusFormat(execution, undefined, t, askDataSceneNameById);
                  const isRunning = execution?.steps.some(s => s.status === 'running') || false;

                  return (
                    <ManusRightPanel
                      activeStep={activeStep}
                      outputs={outputs}
                      isRunning={isRunning}
                      artifacts={artifacts.filter(a => a.messageId === activeViewMsg?.id)}
                      onArtifactClick={artifact => {
                        if (artifact.type === 'html') {
                          setPreviewArtifact(artifact as Artifact);
                          setRightPanelView('html-preview');
                        } else if (artifact.type === 'code' && artifact.stepId) {
                          setSelectedStepId(artifact.stepId);
                          setRightPanelView('execution');
                          if (activeViewMsg?.id && execution) {
                            setExecutionMap(prev => ({
                              ...prev,
                              [activeViewMsg.id!]: {
                                ...prev[activeViewMsg.id!],
                                activeStepId: artifact.stepId!,
                              },
                            }));
                          }
                        } else if (artifact.type === 'file') {
                          const artifactFilePath =
                            artifact.filePath || artifact.content?.file_path || artifact.content?.path || '';
                          if (/\.(png|jpg|jpeg|gif|webp|svg|bmp)$/i.test(artifact.name)) {
                            setPreviewArtifact(artifact as Artifact);
                            setRightPanelView('image-preview');
                            setRightPanelCollapsed(false);
                          } else if (/\.csv$/i.test(artifact.name) || /\.csv$/i.test(artifactFilePath)) {
                            setPreviewArtifact(artifact as Artifact);
                            setRightPanelView('csv-preview');
                            setRightPanelCollapsed(false);
                          } else {
                            downloadArtifact(artifact as Artifact);
                          }
                        } else if (artifact.type === 'image') {
                          setPreviewArtifact(artifact as Artifact);
                          setRightPanelView('image-preview');
                          setRightPanelCollapsed(false);
                        }
                      }}
                      onArtifactDownload={artifact => downloadArtifact(artifact as Artifact)}
                      panelView={rightPanelView}
                      onPanelViewChange={setRightPanelView}
                      previewArtifact={previewArtifact}
                      skillName={createdSkillNames[activeViewMsg?.id || ''] || null}
                      summaryContent={streamingSummary || activeViewMsg?.context || ''}
                      isSummaryStreaming={!_summaryComplete && !!streamingSummary}
                    />
                  );
                })()}
              </div>
            </div>
          ) : (
            // Welcome Mode: Display Hero Section
            <div className='industrial-welcome relative flex-1 flex flex-col items-center justify-center px-6 py-4 overflow-y-auto'>
              <div className='industrial-welcome-content w-full max-w-[860px] flex flex-col items-center animate-fade-in-up'>
                <div className='terminal-only terminal-window-title'>
                  <span>DATRIX / TERMINAL</span>
                  <span aria-hidden='true'>[ ~ / workspace ]</span>
                </div>
                <div className='terminal-only terminal-intro'>
                  <div className='terminal-command-line'>
                    <span>datrix@workspace</span>:~$ datrix
                  </div>
                  <pre className='terminal-wordmark' aria-label='Datrix'>{`╔╦╗╔═╗╔╦╗╦═╗╦═╗ ╦
 ║║╠═╣ ║ ╠╦╝║╔╩╦╝
═╩╝╩ ╩ ╩ ╩╚═╩╩ ╚═`}</pre>
                  <p>用自然语言查询数据、调用技能、生成报告。</p>
                  <div className='terminal-help'>
                    <span>ENTER</span> 发送问题 <span>SHIFT + ENTER</span> 换行 <span>/</span> 选择技能
                  </div>
                </div>
                <div className='industrial-hero-header w-full flex flex-col items-center'>
                  <h1
                    className={`industrial-hero-title text-4xl md:text-5xl text-gray-900 dark:text-gray-100 text-center flex items-center gap-4 ${
                      conversationId ? 'mb-3' : 'mb-8'
                    }`}
                  >
                    <div className='w-14 h-14 rounded-xl bg-white dark:bg-[#1a1b1e] shadow-md flex items-center justify-center flex-shrink-0'>
                      <Image src='/datrix-brand.png' alt='Datrix' width={40} height={40} className='object-contain' />
                    </div>
                    <span className='industrial-hero-name'>
                      {conversationId ? '当前对话暂无历史消息' : t('home_title')}
                    </span>
                  </h1>
                  {conversationId && (
                    <p className='mb-6 text-center text-sm text-gray-400 dark:text-gray-500'>
                      该会话已打开，可在下方继续输入。
                    </p>
                  )}
                </div>

                {/* Input Box Container - Premium Layered Style */}
                <div className='industrial-command-region w-full relative'>
                  {/* Outer Frame - Floating Effect */}
                  <div className='industrial-command-frame w-full relative transition-all duration-500 rounded-[28px] shadow-[0_16px_48px_rgba(0,0,0,0.12),0_6px_20px_rgba(0,0,0,0.08)] hover:shadow-[0_24px_64px_rgba(0,0,0,0.2),0_12px_32px_rgba(0,0,0,0.1)] dark:shadow-[0_16px_48px_rgba(0,0,0,0.4)] dark:hover:shadow-[0_24px_64px_rgba(0,0,0,0.5)]'>
                    {/* White Inner Box - Clean Glass Card */}
                    <div className='industrial-command-shell bg-white/95 backdrop-blur-md dark:bg-[#1e1f24]/95 rounded-[28px] border border-gray-100 dark:border-[#33353b] shadow-[inset_0_1px_0_rgba(255,255,255,1)] dark:shadow-[inset_0_1px_0_rgba(255,255,255,0.05)] p-5 relative z-10'>
                      <div className='terminal-only terminal-command-line terminal-input-prompt'>
                        <span>datrix@workspace</span>:~$ <span className='terminal-prompt-action'>ask</span>
                      </div>
                      {/* Uploaded File Tags */}
                      {uploadedFiles.length > 0 && (
                        <div className='flex flex-wrap gap-2 mb-2'>
                          {uploadedFiles.map((file, index) => (
                            <Tag
                              key={`${file.name}-${file.size}-${index}`}
                              closable
                              onClose={() => removeUploadedFile(file)}
                              className='flex items-center gap-1 bg-green-50 border-green-200 text-green-700 px-3 py-1 rounded-full'
                            >
                              <FileExcelOutlined /> <span className='font-medium ml-1'>{file.name}</span>
                            </Tag>
                          ))}
                        </div>
                      )}

                      <SelectedSceneTags
                        scenes={selectedScenes}
                        onRemove={handleRemoveScene}
                        onToggle={handleToggleScene}
                      />

                      <Input.TextArea
                        ref={heroInputRef}
                        value={query}
                        onChange={e => {
                          const newValue = e.target.value;
                          setQuery(newValue);
                          if (newValue === '/' && !isSkillPanelOpen && !selectedSkill) {
                            setIsSkillPanelOpen(true);
                          }
                        }}
                        onPressEnter={e => {
                          if (!e.shiftKey) {
                            e.preventDefault();
                            if (!loading) handleStart();
                          }
                        }}
                        placeholder={
                          selectedScenes.length === 1
                            ? `向「${selectedScenes[0].name || selectedScenes[0].scene_id}」提问，例如按时间、部门或指标统计...`
                            : selectedScenes.length > 1
                              ? `在已挂载的 ${selectedScenes.length} 个查数场景中联合提问...`
                              : t('ask_data_question') || 'Ask a question, upload a CSV, or generate a report...'
                        }
                        autoSize={{ minRows: 3, maxRows: 8 }}
                        className='industrial-command-input text-lg resize-none !border-none !shadow-none !bg-transparent px-2 py-2 mb-2'
                        style={{ backgroundColor: 'transparent' }}
                      />

                      {/* Input Toolbar */}
                      <div className='industrial-command-toolbar flex items-center justify-between px-1 mt-1'>
                        <div className='flex items-center gap-4'>
                          {/* Add Button with Dropdown Menu */}
                          <Dropdown
                            menu={{
                              items: [
                                {
                                  key: 'upload',
                                  label: (
                                    <Upload {...uploadProps}>
                                      <div className='w-full'>{t('add_from_local')}</div>
                                    </Upload>
                                  ),
                                  icon: <PaperClipOutlined />,
                                },
                                {
                                  key: 'skill',
                                  label: t('use_skill'),
                                  icon: <ThunderboltOutlined />,
                                  onClick: () => setIsSkillPanelOpen(true),
                                },
                              ],
                            }}
                            trigger={['click']}
                          >
                            <Tooltip title={t('add_context')}>
                              <Button
                                type='text'
                                shape='circle'
                                size='small'
                                icon={<PlusOutlined />}
                                className='slate-composer-action-btn flex items-center justify-center text-gray-500 hover:text-violet-600 bg-gradient-to-b from-white to-gray-50 dark:from-[#2a2b2f] dark:to-[#1e1f24] dark:text-gray-300 border border-gray-200/80 dark:border-white/10 shadow-[0_1px_2px_rgba(0,0,0,0.05),inset_0_1px_0_rgba(255,255,255,1)] dark:shadow-[0_1px_2px_rgba(0,0,0,0.2),inset_0_1px_0_rgba(255,255,255,0.05)] hover:-translate-y-[0.5px] hover:shadow-[0_2px_4px_rgba(0,0,0,0.06),inset_0_1px_0_rgba(255,255,255,1)] dark:hover:border-white/20 transition-all flex-shrink-0'
                              />
                            </Tooltip>
                          </Dropdown>

                          {/* Skill Selector Button with Badge - Purple Gradient */}
                          <Popover
                            trigger='click'
                            placement='topLeft'
                            open={isSkillPanelOpen}
                            onOpenChange={setIsSkillPanelOpen}
                            overlayClassName='manus-skill-menu'
                            overlayInnerStyle={{ padding: 0, borderRadius: 12 }}
                            content={
                              <div className='w-[320px] bg-white dark:bg-[#2c2d31] rounded-xl shadow-xl overflow-hidden'>
                                <div className='p-3 border-b border-gray-100 dark:border-gray-700'>
                                  <Input
                                    placeholder={t('search_skill')}
                                    prefix={<SearchOutlined className='text-gray-400' />}
                                    value={skillSearchQuery}
                                    onChange={e => setSkillSearchQuery(e.target.value)}
                                    className='rounded-lg'
                                    allowClear
                                    size='small'
                                  />
                                </div>
                                <div className='max-h-[300px] overflow-y-auto'>
                                  {(skillsList || [])
                                    .filter(
                                      skill =>
                                        !skillSearchQuery ||
                                        skill.name.toLowerCase().includes(skillSearchQuery.toLowerCase()) ||
                                        skill.description.toLowerCase().includes(skillSearchQuery.toLowerCase()),
                                    )
                                    .map(skill => (
                                      <div
                                        key={skill.id}
                                        onClick={() => {
                                          if (selectedSkill?.id === skill.id) {
                                            setSelectedSkill(null);
                                            setQuery('');
                                          } else {
                                            setSelectedSkill(skill);
                                            setQuery(`/${skill.name} `);
                                          }
                                          setIsSkillPanelOpen(false);
                                          setSkillSearchQuery('');
                                        }}
                                        className={`flex items-start gap-3 px-3 py-2.5 cursor-pointer transition-all hover:bg-gray-50 dark:hover:bg-gray-800 ${
                                          selectedSkill?.id === skill.id ? 'bg-purple-50 dark:bg-purple-900/20' : ''
                                        }`}
                                      >
                                        <div className='flex-shrink-0 w-7 h-7 rounded-lg bg-gradient-to-br from-purple-500 to-blue-500 flex items-center justify-center text-white text-xs'>
                                          {skill.icon || <ThunderboltOutlined />}
                                        </div>
                                        <div className='flex-1 min-w-0'>
                                          <div className='flex items-center gap-2'>
                                            <span className='font-medium text-sm text-gray-800 dark:text-gray-200'>
                                              {skill.name}
                                            </span>
                                            <span
                                              className={`text-[10px] px-1.5 py-0.5 rounded ${
                                                skill.type === 'official'
                                                  ? 'bg-blue-100 text-blue-600 dark:bg-blue-900/30 dark:text-blue-400'
                                                  : 'bg-gray-100 text-gray-500 dark:bg-gray-700 dark:text-gray-400'
                                              }`}
                                            >
                                              {skill.type === 'official'
                                                ? t('picker_skill_official')
                                                : t('picker_skill_personal')}
                                            </span>
                                          </div>
                                          <p className='text-xs text-gray-500 dark:text-gray-400 mt-0.5 line-clamp-2'>
                                            {skill.description}
                                          </p>
                                        </div>
                                        {selectedSkill?.id === skill.id && (
                                          <CheckCircleFilled className='text-purple-500 flex-shrink-0 text-sm' />
                                        )}
                                      </div>
                                    ))}
                                  {(skillsList || []).filter(
                                    skill =>
                                      !skillSearchQuery ||
                                      skill.name.toLowerCase().includes(skillSearchQuery.toLowerCase()) ||
                                      skill.description.toLowerCase().includes(skillSearchQuery.toLowerCase()),
                                  ).length === 0 && (
                                    <div className='text-center py-8 text-gray-400'>
                                      <ThunderboltOutlined className='text-2xl mb-2 opacity-50' />
                                      <div className='text-xs'>
                                        {skillSearchQuery ? t('picker_skill_no_match') : t('picker_skill_empty')}
                                      </div>
                                    </div>
                                  )}
                                </div>
                                <div className='border-t border-gray-100 dark:border-gray-700 px-3 py-2 flex items-center justify-end bg-gray-50/50 dark:bg-gray-900/50'>
                                  <span className='text-[10px] text-gray-400'>
                                    {t('picker_skill_count', { count: (skillsList || []).length })}
                                  </span>
                                </div>
                              </div>
                            }
                          >
                            <Tooltip
                              title={
                                selectedSkill ? t('skill_selected', { name: selectedSkill.name }) : t('select_skill')
                              }
                            >
                              <Button
                                type='text'
                                shape='circle'
                                size='small'
                                className={`slate-skill-btn relative flex items-center justify-center flex-shrink-0 transition-all ${
                                  selectedSkill
                                    ? 'slate-skill-btn-active bg-gradient-to-br from-[#a78bfa] to-[#7c3aed] text-white border border-transparent shadow-[0_2px_4px_rgba(139,92,246,0.3),inset_0_1px_0_rgba(255,255,255,0.3)] hover:-translate-y-[0.5px] hover:shadow-[0_4px_8px_rgba(139,92,246,0.4),inset_0_1px_0_rgba(255,255,255,0.3)]'
                                    : 'text-gray-500 hover:text-violet-600 bg-gradient-to-b from-white to-gray-50 dark:from-[#2a2b2f] dark:to-[#1e1f24] dark:text-gray-300 border border-gray-200/80 dark:border-white/10 shadow-[0_1px_2px_rgba(0,0,0,0.05),inset_0_1px_0_rgba(255,255,255,1)] dark:shadow-[0_1px_2px_rgba(0,0,0,0.2),inset_0_1px_0_rgba(255,255,255,0.05)] hover:-translate-y-[0.5px] hover:shadow-[0_2px_4px_rgba(0,0,0,0.06),inset_0_1px_0_rgba(255,255,255,1)] dark:hover:border-white/20'
                                }`}
                              >
                                <div className='relative'>
                                  <ThunderboltOutlined className={selectedSkill ? 'text-white' : ''} />
                                  {selectedSkill && (
                                    <span className='absolute -top-1.5 -right-1.5 bg-white text-[#7c3aed] text-[8px] rounded-full w-3.5 h-3.5 flex items-center justify-center font-bold shadow-sm ring-1 ring-[#7c3aed]/30'>
                                      1
                                    </span>
                                  )}
                                </div>
                              </Button>
                            </Tooltip>
                          </Popover>

                          <ScenePickerToolbarButton
                            scenesCount={availableScenes.length}
                            selectedScenes={selectedScenes}
                            onClick={() => setIsSceneDrawerOpen(true)}
                          />

                          {/* Separator dot */}
                          <div className='w-px h-4 bg-gray-200 dark:bg-gray-700 mx-0.5' />

                          {/* Model Selector */}
                          <div className='model-selector-premium'>
                            <ModelSelector onChange={val => setModel(val)} />
                          </div>
                        </div>

                        <div className='flex items-center gap-3'>
                          <ContextUsageBar
                            used={contextStatus.used_tokens}
                            budget={contextStatus.max_tokens}
                            ratio={contextStatus.usage_percent / 100}
                            state={contextStatus.state}
                            compactLayer={contextStatus.layer}
                            variant='compact'
                            className='mr-0.5'
                          />

                          {/* Send Button with blue gradient + gloss */}
                          <Button
                            type='primary'
                            shape='circle'
                            size='large'
                            icon={loading ? <StopOutlined /> : <ArrowUpOutlined />}
                            onClick={() => (loading ? handleCancelRun() : handleStart())}
                            disabled={!loading && !query.trim() && uploadedFiles.length === 0}
                            className={`dashboard-chat-send-button group/send relative overflow-hidden border-none shadow-lg transition-all duration-200 ${
                              loading
                                ? 'slate-send-loading bg-gradient-to-br from-[#ef4444] to-[#dc2626] hover:shadow-red-300/40 hover:shadow-xl hover:scale-105'
                                : query.trim() || uploadedFiles.length > 0
                                  ? 'slate-send-ready bg-gradient-to-br from-[#3b82f6] to-[#2563eb] hover:shadow-blue-300/40 hover:shadow-xl hover:scale-105'
                                  : 'slate-send-disabled bg-gray-200 text-gray-400'
                            }`}
                            style={
                              loading
                                ? { background: 'linear-gradient(135deg, #ef4444, #dc2626)' }
                                : query.trim() || uploadedFiles.length > 0
                                  ? { background: 'linear-gradient(135deg, #3b82f6, #2563eb)' }
                                  : undefined
                            }
                          >
                            {(loading || query.trim() || uploadedFiles.length > 0) && (
                              <span
                                className='slate-send-gloss absolute inset-0 opacity-0 group-hover/send:opacity-100 transition-opacity duration-300 pointer-events-none'
                                style={{
                                  background:
                                    'linear-gradient(105deg, transparent 40%, rgba(255,255,255,0.25) 45%, rgba(255,255,255,0.35) 50%, rgba(255,255,255,0.25) 55%, transparent 60%)',
                                  animation: 'glossSweepHero 1.8s ease-in-out infinite',
                                }}
                              />
                            )}
                          </Button>
                        </div>
                        <style
                          dangerouslySetInnerHTML={{
                            __html: `@keyframes glossSweepHero { 0% { transform: translateX(-100%); } 100% { transform: translateX(100%); } }`,
                          }}
                        />
                      </div>
                    </div>
                  </div>
                </div>
                {!conversationId && (
                  <HomeScenePillBar
                    scenes={availableScenes}
                    selectedSceneIds={selectedScenes.map(scene => scene.scene_id)}
                    loading={availableScenesLoading}
                    onToggleScene={handleToggleScene}
                    onOpenDrawer={() => setIsSceneDrawerOpen(true)}
                  />
                )}
                <div className='terminal-only terminal-window-status'>
                  <span>{loading ? '[ 执行中 ]' : '[ 等待输入 ]'}</span>
                  <span>UTF-8 / 自然语言</span>
                </div>
              </div>
              <p className='industrial-hero-slogan absolute bottom-6 left-6 right-6 text-center text-sm text-gray-400 dark:text-gray-500 md:text-base'>
                {t('home_subtitle')}
              </p>
            </div>
          )}
        </div>
        <SceneCatalogDrawer
          open={isSceneDrawerOpen}
          scenes={availableScenes}
          selectedSceneIds={selectedScenes.map(scene => scene.scene_id)}
          onClose={() => {
            setIsSceneDrawerOpen(false);
            focusActiveInput();
          }}
          onToggleScene={handleToggleScene}
          onClearSelection={() => setSelectedScenes([])}
        />
        <ConfirmDialog confirmation={pendingConfirmation} onApprove={approve} onDeny={deny} onDismiss={dismiss} />
      </div>
    </ConfigProvider>
  );
};

export default Playground;
