// 所有请求均由 AstrBot 父页面携带登录身份，插件页不接触令牌。
async function unwrap(result) {
    const data = await result;
    if (data?.error_code) {
        const error = new Error(data.error || data.message || '请求失败');
        error.status = data.error_code;
        error.payload = data;
        throw error;
    }
    return data;
}

const get = (endpoint, params) => unwrap(bridge.apiGet(endpoint, params));
const post = (endpoint, body = {}) => unwrap(bridge.apiPost(endpoint, body));
const ApiClient = Object.freeze({
    getStatus: () => get('status'),
    getConfig: () => get('config'),
    getConfigSchema: () => get('config-schema'),
    getPersonas: () => get('personas'),
    updateConfig: payload => post('config', payload),
    listSessions: () => get('session-config/sessions'),
    getSessionConfig: umo => get('session-config', { umo }),
    getSessionPersona: umo => get('persona-preview', { umo }),
    updateSessionConfig: (umo, payload) => post('session-config', { ...payload, umo }),
    resetSessionConfig: umo => post('session-config/reset', { umo }),
    listJobs: () => get('jobs'),
    listMarkdownFiles: () => get('markdown-files'),
    getMarkdownFile: file_path => get('markdown-files/content', { file_path }),
    getNotifications: () => get('notifications'),
    readNotification: id => post('notifications/read', { id }),
    readAllNotifications: () => post('notifications/read-all'),
    refreshNotifications: () => post('notifications/refresh'),
    finishTimer: (umo, timer_kind) => post('timers/finish', { umo, timer_kind }),
    resetTimer: (umo, timer_kind) => post('timers/reset', { umo, timer_kind }),
    openDirectory: path => post('open-directory', { path }),
    reloadPlugin: () => post('plugin/reload'),
    restartAstrbot: () => post('astrbot/restart'),
    triggerJob: umo => post('jobs/trigger', { umo }),
    cancelJob: umo => post('jobs/cancel', { umo }),
    rescheduleJob: umo => post('jobs/reschedule', { umo }),
});

function useApi() {
    return ApiClient;
}
