import { STORAGE_INTERFACE_STYLE_KEY } from '@/utils/constants/index';
import { DEFAULT_INTERFACE_STYLE } from '@/utils/interface-style';
import { createCache, StyleProvider } from '@ant-design/cssinjs';
import Document, { DocumentContext, Head, Html, Main, NextScript } from 'next/document';
import { doExtraStyle } from '../genAntdCss';

class MyDocument extends Document {
  static async getInitialProps(ctx: DocumentContext) {
    const cache = createCache();
    let fileName = '';
    const originalRenderPage = ctx.renderPage;
    ctx.renderPage = () =>
      originalRenderPage({
        enhanceApp: App => props => (
          <StyleProvider cache={cache} hashPriority='high'>
            <App {...props} />
          </StyleProvider>
        ),
      });
    const initialProps = await Document.getInitialProps(ctx);

    fileName = doExtraStyle({
      cache,
    });

    return {
      ...initialProps,
      styles: (
        <>
          {initialProps.styles}
          {/* 1.2 inject css */}
          {fileName && <link rel='stylesheet' href={`/${fileName}`} />}
        </>
      ),
    };
  }

  render() {
    return (
      <Html lang='en'>
        <Head>
          <script
            dangerouslySetInnerHTML={{
              __html: `(function(){try{var s=localStorage.getItem('${STORAGE_INTERFACE_STYLE_KEY}');var st=s==='slate'||s==='slate-light'||s==='dashboard'?s:'${DEFAULT_INTERFACE_STYLE}';document.documentElement.dataset.interfaceStyle=st;if(st==='slate'){document.documentElement.classList.add('dark');}}catch(e){document.documentElement.dataset.interfaceStyle='${DEFAULT_INTERFACE_STYLE}';}})();`,
            }}
          />
          <link rel='icon' href='/favicon.ico' sizes='any' />
          <link rel='icon' type='image/png' href='/datrix-brand.png' />
          <link rel='apple-touch-icon' href='/datrix-brand.png' />
          <meta name='description' content='由智能体矩阵驱动的数据分析工具' />
          <meta property='og:description' content='Data intelligence through coordinated agents.' />
          <meta property='og:title' content='Datrix' />
        </Head>
        <body>
          <Main />
          <NextScript />
        </body>
      </Html>
    );
  }
}

export default MyDocument;
