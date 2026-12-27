// 只在相应图表需要时下载绘图库。并发调用共用同一个加载过程，失败后允许重试。
(() => {
    const libraries = new Map([
        ['echarts', ['echarts', '/static/echarts.min.js?v=20261119a']],
        ['lightweight', ['LightweightCharts', '/static/lightweight-charts.standalone.production.js?v=20261119a']],
    ]);
    const pending = new Map();

    function load(name) {
        if (!libraries.has(name)) return Promise.reject(new Error('未知图表库'));
        const [globalName, src] = libraries.get(name);
        if (window[globalName]) return Promise.resolve(window[globalName]);
        if (pending.has(name)) return pending.get(name);

        const promise = new Promise((resolve, reject) => {
            const script = document.createElement('script');
            script.src = src;
            script.async = true;
            script.onerror = () => {
                script.remove();
                reject(new Error('图表库加载失败，请重试'));
            };
            script.onload = () => window[globalName] ? resolve(window[globalName]) : script.onerror();
            document.head.appendChild(script);
        }).finally(() => pending.delete(name));
        pending.set(name, promise);
        return promise;
    }

    window.JTCharts = { load };
})();
