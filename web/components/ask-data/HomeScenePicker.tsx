import type { Capability } from '@/utils/ask-data';
import {
  ArrowRightOutlined,
  CheckOutlined,
  CloseOutlined,
  DatabaseOutlined,
  RightOutlined,
  SearchOutlined,
} from '@ant-design/icons';
import { Button, Drawer, Empty, Input, Popover, Tooltip } from 'antd';
import Link from 'next/link';
import React, { useMemo, useState } from 'react';

export const MAX_SELECTED_ASK_DATA_SCENES = 5;

function getSceneDescription(description?: string | null): string {
  const raw = String(description || '').trim();
  return raw || '暂无场景说明';
}

interface SceneHoverCardProps {
  scene: Capability;
  selected: boolean;
  onToggle: (scene: Capability) => void;
}

const SceneHoverCard: React.FC<SceneHoverCardProps> = ({ scene, selected, onToggle }) => {
  const description = useMemo(() => getSceneDescription(scene.description), [scene.description]);
  const detailHref = `/ask-data/scenes/detail?scene_id=${encodeURIComponent(scene.scene_id)}`;

  return (
    <div className='home-scene-popover w-[336px] max-w-[82vw]'>
      <div className='flex items-start justify-between gap-2 mb-2'>
        <div className='flex items-center gap-2 min-w-0'>
          <span className='home-scene-popover-icon'>
            <DatabaseOutlined />
          </span>
          <span className='home-scene-popover-title truncate'>{scene.name || scene.scene_id}</span>
        </div>
        {selected && <span className='home-scene-popover-badge flex-shrink-0'>已挂载</span>}
      </div>

      <p className='home-scene-popover-summary'>{description}</p>

      <div className='home-scene-popover-footer'>
        <Link href={detailHref} className='home-scene-popover-link'>
          查看详情
          <ArrowRightOutlined className='text-[11px]' />
        </Link>
        <button
          type='button'
          className={`home-scene-popover-action ${selected ? 'is-selected' : ''}`}
          onClick={e => {
            e.preventDefault();
            e.stopPropagation();
            onToggle(scene);
          }}
        >
          {selected ? '取消挂载' : '挂载提问'}
        </button>
      </div>
    </div>
  );
};

interface SelectedSceneTagsProps {
  scenes: Capability[];
  onRemove: (sceneId: string) => void;
  onToggle?: (scene: Capability) => void;
}

export const SelectedSceneTags: React.FC<SelectedSceneTagsProps> = ({ scenes, onRemove, onToggle }) => {
  if (!scenes.length) return null;

  return (
    <div className='home-scene-selected-list flex flex-wrap items-center gap-1.5 mb-2'>
      {scenes.map(scene => (
        <Popover
          key={scene.scene_id}
          trigger='hover'
          placement='topLeft'
          mouseEnterDelay={0.28}
          overlayClassName='home-scene-popover-overlay'
          content={
            <SceneHoverCard
              scene={scene}
              selected
              onToggle={target => (onToggle ? onToggle(target) : onRemove(target.scene_id))}
            />
          }
        >
          <span className='home-scene-tag'>
            <DatabaseOutlined className='home-scene-tag-icon' />
            <span className='home-scene-tag-name'>{scene.name || scene.scene_id}</span>
            <button
              type='button'
              aria-label={`移除场景 ${scene.name || scene.scene_id}`}
              className='home-scene-tag-close'
              onClick={e => {
                e.preventDefault();
                e.stopPropagation();
                onRemove(scene.scene_id);
              }}
            >
              <CloseOutlined />
            </button>
          </span>
        </Popover>
      ))}
    </div>
  );
};

interface HomeScenePillBarProps {
  scenes: Capability[];
  selectedSceneIds: string[];
  loading?: boolean;
  onToggleScene: (scene: Capability) => void;
  onOpenDrawer: () => void;
}

const MAX_INLINE_PILLS = 5;

export const HomeScenePillBar: React.FC<HomeScenePillBarProps> = ({
  scenes,
  selectedSceneIds,
  loading = false,
  onToggleScene,
  onOpenDrawer,
}) => {
  const selectedIdSet = useMemo(() => new Set(selectedSceneIds), [selectedSceneIds]);

  // Keep pinned scenes visible in the compact inline strip even when selected from the drawer.
  const visibleScenes = useMemo(() => {
    if (scenes.length <= MAX_INLINE_PILLS) return scenes;
    const pinned = scenes.filter(scene => selectedIdSet.has(scene.scene_id));
    const others = scenes.filter(scene => !selectedIdSet.has(scene.scene_id));
    return [...pinned, ...others].slice(0, MAX_INLINE_PILLS);
  }, [scenes, selectedIdSet]);

  if (loading || scenes.length === 0) return null;

  const hiddenCount = Math.max(0, scenes.length - visibleScenes.length);

  return (
    <div className='home-scene-bar' aria-label='当前账号可用的查数场景'>
      <div className='home-scene-bar-label'>
        <DatabaseOutlined className='home-scene-bar-label-icon' />
        <span>可查场景</span>
        <span className='home-scene-bar-count'>{scenes.length}</span>
      </div>

      <div className='home-scene-pill-list'>
        {visibleScenes.map(scene => {
          const selected = selectedIdSet.has(scene.scene_id);
          return (
            <Popover
              key={scene.scene_id}
              trigger='hover'
              placement='bottom'
              mouseEnterDelay={0.22}
              overlayClassName='home-scene-popover-overlay'
              content={<SceneHoverCard scene={scene} selected={selected} onToggle={onToggleScene} />}
            >
              <button
                type='button'
                className={`home-scene-pill ${selected ? 'home-scene-pill-active' : ''}`}
                aria-pressed={selected}
                onClick={() => onToggleScene(scene)}
              >
                {selected && <CheckOutlined className='home-scene-pill-check' />}
                <span className='home-scene-pill-text'>{scene.name || scene.scene_id}</span>
              </button>
            </Popover>
          );
        })}

        <button type='button' className='home-scene-more-btn' onClick={onOpenDrawer}>
          <span>{hiddenCount > 0 ? `全部 ${scenes.length} 个` : '全部'}</span>
          <RightOutlined className='text-[10px]' />
        </button>
      </div>
    </div>
  );
};

interface ScenePickerToolbarButtonProps {
  scenesCount: number;
  selectedScenes: Capability[];
  onClick: () => void;
}

export const ScenePickerToolbarButton: React.FC<ScenePickerToolbarButtonProps> = ({
  scenesCount,
  selectedScenes,
  onClick,
}) => {
  if (scenesCount <= 0) return null;

  const selectedCount = selectedScenes.length;
  const tooltipTitle =
    selectedCount > 0
      ? `已挂载查数场景：${selectedScenes.map(s => s.name || s.scene_id).join('、')}`
      : `选择查数场景（当前账号可用 ${scenesCount} 个）`;

  return (
    <Tooltip title={tooltipTitle}>
      <Button
        type='text'
        shape='circle'
        size='small'
        onClick={onClick}
        className={`home-scene-toolbar-btn slate-composer-action-btn relative flex items-center justify-center flex-shrink-0 transition-all ${
          selectedCount > 0
            ? 'home-scene-toolbar-btn-active'
            : 'text-gray-500 hover:text-violet-600 bg-gradient-to-b from-white to-gray-50 dark:from-[#2a2b2f] dark:to-[#1e1f24] dark:text-gray-300 border border-gray-200/80 dark:border-white/10 shadow-[0_1px_2px_rgba(0,0,0,0.05),inset_0_1px_0_rgba(255,255,255,1)] dark:shadow-[0_1px_2px_rgba(0,0,0,0.2),inset_0_1px_0_rgba(255,255,255,0.05)] hover:-translate-y-[0.5px] hover:shadow-[0_2px_4px_rgba(0,0,0,0.06),inset_0_1px_0_rgba(255,255,255,1)] dark:hover:border-white/20'
        }`}
      >
        <div className='relative'>
          <DatabaseOutlined />
          {selectedCount > 0 && <span className='home-scene-toolbar-badge'>{selectedCount}</span>}
        </div>
      </Button>
    </Tooltip>
  );
};

interface SceneCatalogDrawerProps {
  open: boolean;
  scenes: Capability[];
  selectedSceneIds: string[];
  onClose: () => void;
  onToggleScene: (scene: Capability) => void;
  onClearSelection: () => void;
}

export const SceneCatalogDrawer: React.FC<SceneCatalogDrawerProps> = ({
  open,
  scenes,
  selectedSceneIds,
  onClose,
  onToggleScene,
  onClearSelection,
}) => {
  const [keyword, setKeyword] = useState('');
  const selectedIdSet = useMemo(() => new Set(selectedSceneIds), [selectedSceneIds]);

  const filteredScenes = useMemo(() => {
    const queryText = keyword.trim().toLowerCase();
    if (!queryText) return scenes;
    return scenes.filter(item =>
      `${item.name || ''} ${item.description || ''} ${(item.keywords || []).join(' ')}`
        .toLowerCase()
        .includes(queryText),
    );
  }, [scenes, keyword]);

  return (
    <Drawer
      open={open}
      onClose={onClose}
      width={460}
      destroyOnClose={false}
      className='home-scene-drawer'
      title={
        <div className='flex flex-col gap-0.5'>
          <div className='flex items-center gap-2'>
            <DatabaseOutlined className='home-scene-drawer-title-icon' />
            <span className='text-base font-semibold'>可用查数场景</span>
            <span className='home-scene-bar-count'>{scenes.length}</span>
          </div>
          <span className='text-xs font-normal home-scene-drawer-subtitle'>
            仅展示当前账号已授权且已启用的业务场景，点击挂载到输入框（最多 {MAX_SELECTED_ASK_DATA_SCENES} 个）
          </span>
        </div>
      }
      footer={
        <div className='flex items-center justify-between gap-3'>
          <Link href='/ask-data/capabilities' className='home-scene-popover-link' onClick={onClose}>
            进入场景目录
            <ArrowRightOutlined className='text-[11px]' />
          </Link>
          <Button type='primary' onClick={onClose}>
            {selectedSceneIds.length > 0 ? `完成（已挂载 ${selectedSceneIds.length} 个）` : '完成'}
          </Button>
        </div>
      }
    >
      <div className='flex flex-col gap-3'>
        <Input
          allowClear
          value={keyword}
          onChange={e => setKeyword(e.target.value)}
          prefix={<SearchOutlined className='text-gray-400' />}
          placeholder='搜索场景名称、描述或关键词'
          className='home-scene-drawer-search'
        />

        {selectedSceneIds.length > 0 && (
          <div className='home-scene-drawer-selected-bar'>
            <span>
              已挂载 <strong>{selectedSceneIds.length}</strong> / {MAX_SELECTED_ASK_DATA_SCENES}{' '}
              个场景，提问时将限定在所选范围内查询
            </span>
            <button type='button' className='home-scene-drawer-clear' onClick={onClearSelection}>
              清空
            </button>
          </div>
        )}

        {filteredScenes.length === 0 ? (
          <div className='py-12'>
            <Empty description={scenes.length === 0 ? '当前账号暂无已授权的可用查数场景' : '没有匹配的查数场景'} />
          </div>
        ) : (
          <div className='flex flex-col gap-2.5'>
            {filteredScenes.map(scene => {
              const selected = selectedIdSet.has(scene.scene_id);
              const description = getSceneDescription(scene.description);
              const detailHref = `/ask-data/scenes/detail?scene_id=${encodeURIComponent(scene.scene_id)}`;

              return (
                <div
                  key={scene.scene_id}
                  role='button'
                  tabIndex={0}
                  onClick={() => onToggleScene(scene)}
                  onKeyDown={e => {
                    if (e.key === 'Enter' || e.key === ' ') {
                      e.preventDefault();
                      onToggleScene(scene);
                    }
                  }}
                  className={`home-scene-drawer-card ${selected ? 'is-selected' : ''}`}
                >
                  <div className='flex items-start justify-between gap-2 mb-1.5'>
                    <div className='flex items-center gap-2 min-w-0'>
                      <span className={`home-scene-drawer-checkbox ${selected ? 'is-selected' : ''}`}>
                        {selected && <CheckOutlined className='text-[10px]' />}
                      </span>
                      <span className='home-scene-drawer-card-title truncate'>{scene.name || scene.scene_id}</span>
                    </div>
                    <Link
                      href={detailHref}
                      className='home-scene-drawer-detail-link flex-shrink-0'
                      onClick={e => e.stopPropagation()}
                    >
                      详情
                    </Link>
                  </div>

                  <p className='home-scene-drawer-card-summary'>{description}</p>
                </div>
              );
            })}
          </div>
        )}
      </div>
    </Drawer>
  );
};
