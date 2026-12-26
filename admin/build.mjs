// 构建后的目录可直接随插件安装，运行时不需要 Node、CDN 或动态编译 JSX。
import { readFileSync, writeFileSync, mkdirSync, copyFileSync } from 'node:fs';
import { transformSync, buildSync } from 'esbuild';

const out = '../pages/proactive-chat/';
mkdirSync(out, { recursive: true });
const read = path => readFileSync(path, 'utf8');
const scripts = [
    'js/bridge.js',
    'js/theme/tokens.js',
    'js/utils/formatters.js',
    'js/utils/markdown.js',
    'js/domain/time.js',
    'js/domain/session.js',
    'js/domain/progress.js',
    'js/domain/scroll.js',
    'js/hooks/useNow.js',
    'js/hooks/useFeedback.js',
    'js/hooks/useScrollRestore.js',
    'js/hooks/useToast.js',
    'js/context/AppContext.jsx',
    'js/hooks/useApi.js',
    'js/components/TimerCardUI.jsx',
    'js/components/layout/Sidebar.jsx',
    'js/components/layout/Header.jsx',
    'js/views/StatusView.jsx',
    'js/components/config/ConfigShared.js',
    'js/components/config/ConfigField.jsx',
    'js/components/config/useConfigLoader.js',
    'js/components/config/useConfigDraft.js',
    'js/components/config/ConfigEditor.jsx',
    'js/views/ConfigView.jsx',
    'js/views/TasksView.jsx',
    'js/views/NotificationsView.jsx',
    'js/views/MarkdownDocsView.jsx',
    'js/app.jsx',
];
const code = scripts.map(read).join('\n;\n');
writeFileSync(out + 'panel.js', transformSync(code, {
    loader: 'jsx', format: 'iife', minify: true, target: 'es2020',
}).code);

const styles = ['fonts/outfit', 'css/tokens', 'css/boot', 'css/layout', 'css/timer-card',
    'css/status', 'css/content', 'css/theme-dark', 'css/responsive'];
buildSync({
    stdin: { contents: styles.map(path => '@import "./' + path + '.css";').join('\n'),
        loader: 'css', resolveDir: process.cwd() },
    loader: { '.ttf': 'dataurl' }, bundle: true, minify: true, outfile: out + 'panel.css',
});

const libraries = [
    'react/umd/react.production.min.js',
    'react-dom/umd/react-dom.production.min.js',
    '@mui/material/umd/material-ui.production.min.js',
    'marked/marked.min.js',
    'dompurify/dist/purify.min.js',
];
writeFileSync(out + 'vendor.js', libraries.map(file => read('node_modules/' + file)).join('\n;\n'));
copyFileSync('node_modules/mermaid/dist/mermaid.min.js', out + 'mermaid.js');
const licenses = ['react', 'react-dom', '@mui/material', 'marked', 'dompurify', 'mermaid'];
writeFileSync(out + 'LICENSES.txt', licenses.map(name => {
    const license = name === 'marked' ? 'LICENSE.md' : 'LICENSE';
    return name + '\n' + read('node_modules/' + name + '/' + license).trim();
}).join('\n\n') + '\n');
copyFileSync('../logo.png', out + 'logo.png');
copyFileSync('index.html', out + 'index.html');
