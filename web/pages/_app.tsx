import { ChatContext, ChatContextProvider } from '@/app/chat-context';
import { ReactRunManagerProvider, useReactRunManager } from '@/app/react-run-manager';
import SideBar from '@/components/layout/side-bar';
import { installAxiosAuthRetry, installFetchAuthRetry, isAuthExpiryRedirecting } from '@/utils/auth-session';
import { STORAGE_LANG_KEY, STORAGE_USERINFO_KEY } from '@/utils/constants/index';
import {
  DEFAULT_INTERFACE_STYLE,
  getInterfaceStyle,
  isDashboardStyle,
  isSlateLightStyle,
  isSlateStyle,
  type InterfaceStyle,
} from '@/utils/interface-style';
import { App, ConfigProvider, MappingAlgorithm, theme } from 'antd';
import enUS from 'antd/locale/en_US';
import zhCN from 'antd/locale/zh_CN';
import axios from 'axios';
import classNames from 'classnames';
import type { AppProps } from 'next/app';
import Head from 'next/head';
import { useRouter } from 'next/router';
import React, { useContext, useEffect, useRef, useState } from 'react';
import { useTranslation } from 'react-i18next';
import 'reactflow/dist/style.css';
import '../app/i18n';
import '../nprogress.css';
import '../styles/globals.css';
// import TopProgressBar from '@/components/layout/top-progress-bar';

if (typeof window !== 'undefined') {
  installFetchAuthRetry();
  installAxiosAuthRetry(axios);
}

const antdDarkTheme: MappingAlgorithm = (seedToken, mapToken) => {
  return {
    ...theme.darkAlgorithm(seedToken, mapToken),
    colorBgBase: '#232734',
    colorBorder: '#828282',
    colorBgContainer: '#232734',
  };
};

const antdObsidianTheme: MappingAlgorithm = (seedToken, mapToken) => {
  return {
    ...theme.darkAlgorithm(seedToken, mapToken),
    colorBgBase: '#1C1D20',
    colorBgContainer: '#212226',
    colorBgElevated: '#23252A',
    colorBgLayout: '#1C1D20',
    colorBorder: '#33363F',
    colorBorderSecondary: '#2A2C34',
    colorText: '#F3F5F8',
    colorTextSecondary: '#CBD2DC',
    colorTextTertiary: '#939CAD',
    colorTextPlaceholder: '#737C8D',
    colorFillAlter: '#212226',
    colorFillSecondary: '#292B32',
  };
};

function CssWrapper({ children }: { children: React.ReactElement }) {
  const { mode } = useContext(ChatContext);
  const { i18n } = useTranslation();

  useEffect(() => {
    const interfaceStyle = getInterfaceStyle();
    const forceDark = isSlateStyle(interfaceStyle);
    const forceLight = !forceDark && (interfaceStyle === 'terminal' || isDashboardStyle(interfaceStyle));
    const isDark = forceDark || (!forceLight && mode === 'dark');
    document.documentElement.classList.toggle('dark', isDark);
    document.body.classList.toggle('dark', isDark);
    document.body.classList.toggle('light', !isDark);
  }, [mode]);

  useEffect(() => {
    i18n.changeLanguage?.(window.localStorage.getItem(STORAGE_LANG_KEY) || 'zh');
  }, [i18n]);

  useEffect(() => {
    const syncInterfaceStyle = () => {
      const interfaceStyle = getInterfaceStyle();
      document.documentElement.dataset.interfaceStyle = interfaceStyle;
      document.body.classList.toggle('terminal', interfaceStyle === 'terminal');
      document.body.classList.toggle('dashboard', isDashboardStyle(interfaceStyle));
      document.body.classList.toggle('slate', isSlateStyle(interfaceStyle));
      document.body.classList.toggle('slate-light', isSlateLightStyle(interfaceStyle));
      const forceDark = isSlateStyle(interfaceStyle);
      const forceLight = !forceDark && (interfaceStyle === 'terminal' || isDashboardStyle(interfaceStyle));
      const isDark = forceDark || (!forceLight && mode === 'dark');
      document.documentElement.classList.toggle('dark', isDark);
      document.body.classList.toggle('dark', isDark);
      document.body.classList.toggle('light', !isDark);
    };
    syncInterfaceStyle();
    window.addEventListener('dataman-interface-style-change', syncInterfaceStyle);
    return () => window.removeEventListener('dataman-interface-style-change', syncInterfaceStyle);
  }, [mode]);

  return (
    <div className='app-root'>
      {/* <TopProgressBar /> */}
      {children}
    </div>
  );
}

function LayoutWrapper({ children }: { children: React.ReactNode }) {
  const { isAuthenticated, setIsAuthenticated, isMenuExpand, mode } = useContext(ChatContext);
  const { i18n } = useTranslation();
  const [interfaceStyle, setInterfaceStyle] = useState<InterfaceStyle>(DEFAULT_INTERFACE_STYLE);

  const router = useRouter();

  useEffect(() => {
    if (router.pathname === '/login' || router.pathname === '/setup' || router.pathname.startsWith('/share')) {
      setIsAuthenticated(false);
      return;
    }
    let active = true;
    fetch('/api/v1/auth/me', { credentials: 'same-origin' })
      .then(async response => {
        if (!response.ok) throw new Error('AUTH_REQUIRED');
        return response.json();
      })
      .then(user => {
        if (!active) return;
        localStorage.setItem(
          STORAGE_USERINFO_KEY,
          JSON.stringify({
            ...user,
            user_no: user.user_id,
            nick_name: user.display_name || user.username,
            user_channel: 'dataman',
          }),
        );
        setIsAuthenticated(true);
      })
      .catch(() => {
        if (active) {
          setIsAuthenticated(false);
          localStorage.removeItem(STORAGE_USERINFO_KEY);
          if (!isAuthExpiryRedirecting()) {
            router.replace({ pathname: '/login', query: { return_to: router.asPath } });
          }
        }
      });
    return () => {
      active = false;
    };
  }, [router, setIsAuthenticated]);

  useEffect(() => {
    const syncInterfaceStyle = () => setInterfaceStyle(getInterfaceStyle());
    syncInterfaceStyle();
    window.addEventListener('dataman-interface-style-change', syncInterfaceStyle);
    return () => window.removeEventListener('dataman-interface-style-change', syncInterfaceStyle);
  }, []);

  const isPublicPage =
    router.pathname === '/login' || router.pathname === '/setup' || router.pathname.startsWith('/share');
  if (!isAuthenticated && !isPublicPage) {
    return null;
  }

  const renderContent = () => {
    // Hide sidebar for mobile, share pages, and task replay mode (from_task)
    const hideSidebar =
      router.pathname.includes('mobile') || router.pathname.startsWith('/share') || !!router.query.from_task;

    if (
      router.pathname === '/login' ||
      router.pathname === '/setup' ||
      router.pathname.includes('mobile') ||
      router.pathname.startsWith('/share')
    ) {
      return <>{children}</>;
    }
    return (
      <div className='flex h-full min-h-0 w-full overflow-hidden'>
        <Head>
          <meta name='viewport' content='initial-scale=1.0, width=device-width, maximum-scale=1' />
        </Head>
        {router.pathname !== '/construct/app/extra' && !hideSidebar && (
          <div
            className={classNames(
              'app-sidebar-slot transition-[width]',
              isMenuExpand ? 'w-60' : 'w-20',
              isMenuExpand ? 'dashboard-sidebar-slot-expanded' : 'dashboard-sidebar-slot-collapsed',
              'hidden',
              'md:block',
            )}
          >
            <SideBar />
          </div>
        )}
        <div
          className={classNames('dataman-main-workspace flex min-h-0 flex-1 flex-col overflow-hidden relative', {
            'dashboard-chat-host': router.pathname === '/' || router.pathname === '/chat',
          })}
        >
          {children}
        </div>
      </div>
    );
  };

  return (
    <ConfigProvider
      locale={i18n.language === 'en' ? enUS : zhCN}
      theme={{
        token: {
          colorPrimary:
            interfaceStyle === 'terminal'
              ? '#292824'
              : isSlateStyle(interfaceStyle)
                ? '#5B8FD9'
                : isSlateLightStyle(interfaceStyle)
                  ? '#3E73C4'
                  : isDashboardStyle(interfaceStyle)
                    ? '#209F85'
                    : '#0C75FC',
          colorText:
            interfaceStyle === 'terminal'
              ? '#292824'
              : isSlateStyle(interfaceStyle)
                ? '#F5F7FA'
                : isSlateLightStyle(interfaceStyle)
                  ? '#141923'
                  : isDashboardStyle(interfaceStyle)
                    ? '#1B2B27'
                    : undefined,
          colorTextSecondary:
            interfaceStyle === 'terminal'
              ? '#716B60'
              : isSlateStyle(interfaceStyle)
                ? '#C8CFD9'
                : isSlateLightStyle(interfaceStyle)
                  ? '#4E596C'
                  : isDashboardStyle(interfaceStyle)
                    ? '#6F8D83'
                    : undefined,
          colorTextPlaceholder:
            interfaceStyle === 'terminal'
              ? '#8A8174'
              : isSlateStyle(interfaceStyle)
                ? '#848E9F'
                : isSlateLightStyle(interfaceStyle)
                  ? '#8D98AA'
                  : isDashboardStyle(interfaceStyle)
                    ? '#9BB8AE'
                    : undefined,
          colorBgBase:
            interfaceStyle === 'terminal'
              ? '#F3EDE2'
              : isSlateStyle(interfaceStyle)
                ? '#1C1D20'
                : isSlateLightStyle(interfaceStyle)
                  ? '#FFFFFF'
                  : isDashboardStyle(interfaceStyle)
                    ? '#F2F8F1'
                    : undefined,
          colorBgContainer:
            interfaceStyle === 'terminal'
              ? '#FAF6EE'
              : isSlateStyle(interfaceStyle)
                ? '#212226'
                : isSlateLightStyle(interfaceStyle)
                  ? '#FFFFFF'
                  : isDashboardStyle(interfaceStyle)
                    ? '#FFFFFF'
                    : undefined,
          colorBgElevated:
            interfaceStyle === 'terminal'
              ? '#FAF6EE'
              : isSlateStyle(interfaceStyle)
                ? '#23252A'
                : isSlateLightStyle(interfaceStyle)
                  ? '#FFFFFF'
                  : isDashboardStyle(interfaceStyle)
                    ? '#FFFFFF'
                    : undefined,
          colorBorder:
            interfaceStyle === 'terminal'
              ? '#C9C0B1'
              : isSlateStyle(interfaceStyle)
                ? '#363636'
                : isSlateLightStyle(interfaceStyle)
                  ? '#DDE3EC'
                  : isDashboardStyle(interfaceStyle)
                    ? '#E7F1EA'
                    : undefined,
          colorBorderSecondary:
            interfaceStyle === 'terminal'
              ? '#DED5C7'
              : isSlateStyle(interfaceStyle)
                ? '#2D2D2D'
                : isSlateLightStyle(interfaceStyle)
                  ? '#EAEEF4'
                  : isDashboardStyle(interfaceStyle)
                    ? '#E7F1EA'
                    : undefined,
          borderRadius:
            interfaceStyle === 'terminal'
              ? 0
              : isSlateStyle(interfaceStyle) || isSlateLightStyle(interfaceStyle)
                ? 6
                : isDashboardStyle(interfaceStyle)
                  ? 14
                  : 4,
          fontFamily:
            interfaceStyle === 'terminal'
              ? '"JetBrains Mono", "SFMono-Regular", Consolas, "Noto Sans SC", "Microsoft YaHei", monospace'
              : isSlateStyle(interfaceStyle) || isSlateLightStyle(interfaceStyle)
                ? '"Inter", -apple-system, BlinkMacSystemFont, "PingFang SC", "Hiragino Sans GB", "Noto Sans SC", "Microsoft YaHei", system-ui, sans-serif'
                : isDashboardStyle(interfaceStyle)
                  ? '"Manrope", "Inter", "Noto Sans SC", "Microsoft YaHei", system-ui, sans-serif'
                  : undefined,
        },
        algorithm: isSlateStyle(interfaceStyle)
          ? antdObsidianTheme
          : interfaceStyle === 'terminal' || isDashboardStyle(interfaceStyle)
            ? undefined
            : mode === 'dark'
              ? antdDarkTheme
              : undefined,
        components:
          interfaceStyle === 'terminal'
            ? {
                Button: { borderRadius: 0, controlHeight: 32 },
                Input: { borderRadius: 0, controlHeight: 34 },
                Select: { borderRadius: 0, controlHeight: 34 },
                Modal: { borderRadius: 0 },
                Card: { borderRadius: 0 },
                Dropdown: { borderRadius: 0 },
              }
            : isSlateStyle(interfaceStyle)
              ? {
                  Button: { borderRadius: 6, controlHeight: 32 },
                  Input: { borderRadius: 6, controlHeight: 34 },
                  Select: { borderRadius: 6, controlHeight: 34 },
                  Modal: { borderRadius: 10 },
                  Card: { borderRadius: 8 },
                  Dropdown: { borderRadius: 8 },
                  Tabs: { itemSelectedColor: '#8EB9F2', inkBarColor: '#5B8FD9' },
                }
              : isSlateLightStyle(interfaceStyle)
                ? {
                    Button: { borderRadius: 6, controlHeight: 32 },
                    Input: { borderRadius: 6, controlHeight: 34 },
                    Select: { borderRadius: 6, controlHeight: 34 },
                    Modal: { borderRadius: 10 },
                    Card: { borderRadius: 8 },
                    Dropdown: { borderRadius: 8 },
                    Tabs: { itemSelectedColor: '#2E5FA8', inkBarColor: '#3E73C4' },
                  }
                : isDashboardStyle(interfaceStyle)
                  ? {
                      Button: { borderRadius: 12, controlHeight: 36 },
                      Input: { borderRadius: 12, controlHeight: 38 },
                      Select: { borderRadius: 12, controlHeight: 38 },
                      Modal: { borderRadius: 20 },
                      Card: { borderRadius: 20 },
                      Dropdown: { borderRadius: 12 },
                      Tabs: { itemSelectedColor: '#209F85', inkBarColor: '#209F85' },
                    }
                  : undefined,
      }}
    >
      <App className='app-provider-root'>{renderContent()}</App>
    </ConfigProvider>
  );
}

function PersistentMainPage({
  Component,
  pageProps,
}: {
  Component: AppProps['Component'];
  pageProps: AppProps['pageProps'];
}) {
  const router = useRouter();
  const runManager = useReactRunManager();
  const mainPageRef = useRef<{
    Component: AppProps['Component'];
    pageProps: AppProps['pageProps'];
  } | null>(null);
  const isMainPage = router.pathname === '/';
  const isPublicPage =
    router.pathname === '/login' || router.pathname === '/setup' || router.pathname.startsWith('/share');

  useEffect(() => {
    if (isPublicPage) runManager.clear();
  }, [isPublicPage, runManager]);

  if (isPublicPage) {
    mainPageRef.current = null;
    return <Component {...pageProps} />;
  }

  if (isMainPage) {
    mainPageRef.current = { Component, pageProps };
  }

  const mainPage = mainPageRef.current;
  if (!mainPage) return <Component {...pageProps} />;

  return (
    <>
      <div
        className={`h-full min-h-0 w-full ${isMainPage ? 'flex-1' : ''}`}
        style={isMainPage ? undefined : { display: 'none' }}
      >
        <mainPage.Component {...mainPage.pageProps} />
      </div>
      {!isMainPage && <Component {...pageProps} />}
    </>
  );
}

function MyApp({ Component, pageProps }: AppProps) {
  return (
    <ChatContextProvider>
      <ReactRunManagerProvider>
        <CssWrapper>
          <LayoutWrapper>
            <PersistentMainPage Component={Component} pageProps={pageProps} />
          </LayoutWrapper>
        </CssWrapper>
      </ReactRunManagerProvider>
    </ChatContextProvider>
  );
}

export default MyApp;
