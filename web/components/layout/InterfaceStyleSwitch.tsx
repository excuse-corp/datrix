import {
  AppstoreOutlined,
  CheckOutlined,
  CodeOutlined,
  DashboardOutlined,
  LayoutOutlined,
  SkinOutlined,
} from '@ant-design/icons';
import { Dropdown, Tooltip, type MenuProps } from 'antd';
import { useCallback, useEffect, useMemo, useState, type ReactNode } from 'react';

import {
  DEFAULT_INTERFACE_STYLE,
  INTERFACE_STYLES,
  applyInterfaceStyle,
  getInterfaceStyle,
  type InterfaceStyle,
} from '@/utils/interface-style';

type SkinMeta = {
  label: string;
  description: string;
  swatch: string;
  swatchBg: string;
  icon: ReactNode;
};

const SKIN_META: Record<InterfaceStyle, SkinMeta> = {
  default: {
    label: '标准界面',
    description: '经典蓝白默认界面',
    swatch: '#0C75FC',
    swatchBg: '#F7F7F7',
    icon: <LayoutOutlined />,
  },
  industrial: {
    label: '工业归档',
    description: '工程归档风格',
    swatch: '#4B5563',
    swatchBg: '#F3F4F6',
    icon: <SkinOutlined />,
  },
  terminal: {
    label: '终端界面',
    description: '等宽终端风格',
    swatch: '#292824',
    swatchBg: '#F3EDE2',
    icon: <CodeOutlined />,
  },
  dashboard: {
    label: 'Dashboard',
    description: '翡翠绿导航 · 浅绿画布',
    swatch: '#209F85',
    swatchBg: '#F2F8F1',
    icon: <DashboardOutlined />,
  },
  slate: {
    label: '黑曜工作台',
    description: '石墨层次 · 雾霭蓝',
    swatch: '#5B8FD9',
    swatchBg: '#1E1E1E',
    icon: <AppstoreOutlined />,
  },
  'slate-light': {
    label: '素白工作台',
    description: '纯白画布 · 雾霭蓝',
    swatch: '#3E73C4',
    swatchBg: '#FFFFFF',
    icon: <AppstoreOutlined />,
  },
};

const InterfaceStyleSwitch = ({ compact = false }: { compact?: boolean }) => {
  const [style, setStyle] = useState<InterfaceStyle>(DEFAULT_INTERFACE_STYLE);

  useEffect(() => {
    const syncStyle = () => setStyle(getInterfaceStyle());
    syncStyle();
    window.addEventListener('dataman-interface-style-change', syncStyle);
    return () => window.removeEventListener('dataman-interface-style-change', syncStyle);
  }, []);

  const handleSelect = useCallback((next: InterfaceStyle) => {
    applyInterfaceStyle(next);
  }, []);

  const menuItems: MenuProps['items'] = useMemo(
    () =>
      INTERFACE_STYLES.map(key => {
        const meta = SKIN_META[key];
        const isActive = style === key;
        return {
          key,
          onClick: () => handleSelect(key),
          label: (
            <div className='flex items-center justify-between gap-3 py-0.5 min-w-[186px]'>
              <div className='flex items-center gap-2.5 min-w-0'>
                <span
                  className='inline-flex h-5 w-5 shrink-0 items-center justify-center rounded-md border'
                  style={{
                    backgroundColor: meta.swatchBg,
                    borderColor: 'rgba(15, 23, 42, 0.12)',
                  }}
                >
                  <span className='h-2.5 w-2.5 rounded-full' style={{ backgroundColor: meta.swatch }} />
                </span>
                <div className='min-w-0'>
                  <div className='text-[13px] font-medium leading-4 text-gray-900 dark:text-[#E2E2E2]'>
                    {meta.label}
                  </div>
                  <div className='text-[11px] leading-4 text-gray-500 dark:text-[#888888]'>{meta.description}</div>
                </div>
              </div>
              <CheckOutlined
                className={isActive ? 'text-xs opacity-100' : 'text-xs opacity-0'}
                style={{ color: meta.swatch }}
              />
            </div>
          ),
        };
      }),
    [handleSelect, style],
  );

  const currentMeta = SKIN_META[style] || SKIN_META[DEFAULT_INTERFACE_STYLE];
  const tooltipTitle = `界面皮肤：${currentMeta.label}（点击切换）`;

  return (
    <Dropdown menu={{ items: menuItems }} trigger={['click']} placement='topLeft'>
      <Tooltip title={tooltipTitle}>
        <button
          type='button'
          aria-label={tooltipTitle}
          className={compact ? 'interface-style-switch interface-style-switch-compact' : 'interface-style-switch'}
        >
          {currentMeta.icon}
          {!compact && <span>{currentMeta.label}</span>}
        </button>
      </Tooltip>
    </Dropdown>
  );
};

export default InterfaceStyleSwitch;
