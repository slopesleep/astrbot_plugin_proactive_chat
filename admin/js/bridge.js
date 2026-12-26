// AstrBot 的 iframe 使用不透明源，存储仅在当前面板生命周期内有效。
const bridge = window.AstrBotPluginView || window.AstrBotPluginPage;
const panelStorage = new Map();

function confirmAction(message) {
    const dialog = document.getElementById('confirmation');
    if (dialog.open) return Promise.resolve(false);
    document.getElementById('confirm-message').textContent = message;
    dialog.returnValue = 'cancel';
    return new Promise(resolve => {
        dialog.addEventListener('close', () => resolve(dialog.returnValue === 'ok'), { once: true });
        dialog.showModal();
    });
}

function useRealtime(onData) {
    const [connected, setConnected] = React.useState(false);
    React.useEffect(() => {
        if (!bridge.subscribeSSE) return;
        let disposed = false;
        let subscription, retry;
        function reconnect() {
            if (disposed) return;
            setConnected(false);
            clearTimeout(retry);
            retry = setTimeout(connect, 5000);
        }
        async function connect() {
            try {
                subscription = await bridge.subscribeSSE('events', {
                    onOpen: () => { if (!disposed) setConnected(true); },
                    onMessage: ({ parsed }) => { if (!disposed && parsed) onData(parsed); },
                    onClose: reconnect,
                    onError: reconnect,
                });
                if (disposed) bridge.unsubscribeSSE(subscription).catch(() => {});
            } catch {
                reconnect();
            }
        }
        connect();
        return () => {
            disposed = true;
            clearTimeout(retry);
            if (subscription) bridge.unsubscribeSSE(subscription).catch(() => {});
        };
    }, [onData]);
    return connected;
}
