'use strict';
'require view';
'require fs';
'require rpc';

var testing = false;
var lanBytes = 16777216;
var busyMessage = '路由器正在执行另一次测速，请稍后重试。';

return view.extend({
	handleSave: null,
	handleSaveApply: null,
	handleReset: null,

	render: function() {
		var host = E('input', {
			'id': 'wma302-test-host', 'class': 'cbi-input-text', 'type': 'text',
			'placeholder': '192.168.1.100', 'maxlength': 253, 'required': '',
			'autocomplete': 'off', 'spellcheck': 'false'
		});
		var port = E('input', {
			'id': 'wma302-test-port', 'class': 'cbi-input-text', 'type': 'number',
			'min': 1, 'max': 65535, 'required': '', 'value': 5201
		});
		var direction = E('select', { 'id': 'wma302-test-direction', 'class': 'cbi-input-select' }, [
			E('option', { 'value': 'download' }, '下载 · 服务器到路由器'),
			E('option', { 'value': 'upload' }, '上传 · 路由器到服务器')
		]);
		var status = E('p', { 'role': 'status', 'aria-live': 'polite' }, '等待测速。');
		var readings = E('div');
		var start = E('button', { 'class': 'btn cbi-button cbi-button-action', 'type': 'submit' }, '开始测速');
		var form = E('form', {
			'submit': function(event) {
				event.preventDefault();
				if (start.disabled)
					return;

				readings.replaceChildren();
				var server = host.value.trim().replace(/^\[([^\]]+)\]$/, '$1');
				if (!/^[a-z0-9_:][a-z0-9._:-]{0,252}$/i.test(server)) {
					status.textContent = '请输入服务器的 IP 地址或主机名。';
					host.focus();
					return;
				}

				var testDirection = direction.value;
				var endpoint = server.indexOf(':') < 0 ? server : '[' + server + ']';
				endpoint += ':' + Number(port.value);
				[host, port, direction, start].forEach(function(control) { control.disabled = true; });
				status.textContent = '正在测试 ' + endpoint + '，传输持续 8 秒。';
				return fs.exec('/usr/libexec/wma302-speedtest', [server, String(Number(port.value)), testDirection]).then(function(result) {
					if (result.code === 3)
						throw new Error('路由器正在执行另一次测速，请稍后再试。');

					var data;
					try { data = JSON.parse(result.stdout || '{}'); }
					catch (error) { data = {}; }
					var received = data.end && data.end.sum_received;
					if (result.code || !received || !Number.isFinite(received.bits_per_second))
						throw new Error('测速未完成。请确认服务器已运行 iperf3 -s。' +
							(data.error ? ' ' + String(data.error).slice(0, 170) : ''));

					status.textContent = (testDirection === 'download' ? '下载' : '上传') + '测速完成 · ' + endpoint;
					readings.replaceChildren(E('table', { 'class': 'table' }, [
						E('tr', { 'class': 'tr table-titles' }, [
							E('th', { 'class': 'th', 'scope': 'col' }, '接收端平均速率'),
							E('th', { 'class': 'th', 'scope': 'col' }, '接收数据量')
						]),
						E('tr', { 'class': 'tr' }, [
							E('td', { 'class': 'td' }, E('strong', {}, (received.bits_per_second / 1000000).toFixed(1) + ' Mbps')),
							E('td', { 'class': 'td' }, (received.bytes / 1000000).toFixed(1) + ' MB')
						])
					]));
				}).catch(function(error) {
					status.textContent = error.message || '测速服务没有响应。';
				}).finally(function() {
					[host, port, direction, start].forEach(function(control) { control.disabled = false; });
				});
			}
		}, [
			field('wma302-test-host', '测速服务器', host),
			field('wma302-test-port', '端口', port),
			field('wma302-test-direction', '测速方向', direction),
			E('div', { 'class': 'cbi-page-actions' }, start)
		]);

		return E([], [
			E('h2', {}, '网络测速'),
			testPanel('内网测速', '测当前电脑或手机到路由器的速度。', testLan),
			testPanel('公网测速', '由路由器连接 Cloudflare，每次最多使用约 49 MB 流量。', testInternet),
			E('details', { 'class': 'cbi-section' }, [
				E('summary', {}, '指定 iPerf3 服务器'),
				E('p', {}, '在目标设备运行 iperf3 -s，再填写它的地址。'),
				form, status, readings
			])
		]);
	}
});

function field(id, title, input) {
	return E('div', { 'class': 'cbi-value' }, [
		E('label', { 'class': 'cbi-value-title', 'for': id }, title),
		E('div', { 'class': 'cbi-value-field' }, input)
	]);
}

function testPanel(title, description, run) {
	var status = E('p', { 'role': 'status', 'aria-live': 'polite' });
	var down = E('td', { 'class': 'td' }, '—');
	var up = E('td', { 'class': 'td' }, '—');
	var start = E('button', {
		'class': 'btn cbi-button cbi-button-action', 'type': 'button',
		'click': async function() {
			if (testing) {
				status.textContent = busyMessage;
				return;
			}
			testing = start.disabled = true;
			down.textContent = up.textContent = '—';
			status.textContent = '正在测速…';
			try {
				var rates = await run(function(message) { status.textContent = message; });
				var hasDown = Number.isFinite(rates.download_mbps);
				var hasUp = Number.isFinite(rates.upload_mbps);
				down.textContent = hasDown ? rates.download_mbps.toFixed(1) : '—';
				up.textContent = hasUp ? rates.upload_mbps.toFixed(1) : '—';
				status.textContent = hasDown && hasUp ? '测速完成。' : (rates.message || '只测出一个方向的速度，可点击重试。');
			} catch (error) {
				status.textContent = error.message || '测速失败，请重试。';
			} finally {
				testing = start.disabled = false;
			}
		}
	}, '开始' + title);

	return E('div', { 'class': 'cbi-section' }, [
		E('h3', {}, title),
		E('p', {}, description),
		E('table', { 'class': 'table' }, [
			E('tr', { 'class': 'tr table-titles' }, [
				E('th', { 'class': 'th', 'scope': 'col' }, '下载（Mbps）'),
				E('th', { 'class': 'th', 'scope': 'col' }, '上传（Mbps）')
			]),
			E('tr', { 'class': 'tr' }, [down, up])
		]),
		E('div', { 'class': 'cbi-page-actions' }, start), status
	]);
}

async function testInternet() {
	var result = await fs.exec('/usr/libexec/wma302-internet-speedtest', []);
	if (result.code === 3)
		throw new Error(busyMessage);
	if (result.code)
		throw new Error('公网测速未能启动，请重试。');
	var rates = JSON.parse(result.stdout || '{}');
	var download = Number.isFinite(rates.download_mbps);
	var upload = Number.isFinite(rates.upload_mbps);
	if (!download || !upload) {
		var failed = !download && !upload ? '公网测速' : (download ? '公网测速上传' : '公网测速下载');
		var code = download ? rates.upload_error : rates.download_error;
		rates.message = failed + '失败。' + internetError(code);
		if (!download && !upload)
			throw new Error(rates.message);
	}
	return rates;
}

async function testLan(progress) {
	progress('正在测量内网下载速度…');
	var download = await measureLan('GET');
	progress('正在测量内网上传速度…');
	var upload = await measureLan('POST').catch(function() { return null; });
	return { download_mbps: download, upload_mbps: upload };
}

async function measureLan(method) {
	var sid = rpc.getSessionID();
	if (!/^[0-9a-f]{32}$/.test(sid) || /^0{32}$/.test(sid))
		throw new Error('LuCI 登录已失效，请重新登录后重试。');
	var path = L.env.cgi_base + '/wma302-lan-speedtest';
	var controller = new AbortController();
	var timer = window.setTimeout(function() { controller.abort(); }, 14000);
	var options = {
		method: method, cache: 'no-store', credentials: 'same-origin',
		redirect: 'error', signal: controller.signal,
		headers: { Authorization: 'Bearer ' + sid }
	};
	if (method === 'POST')
		options.body = new Uint8Array(lanBytes);

	try {
		var start = performance.now();
		var response = await fetch(path, options);
		if (response.status === 403)
			throw new Error('内网测速需要 LuCI 管理权限，请重新登录后重试。');
		if (response.status === 409)
			throw new Error(busyMessage);
		if (method === 'GET') {
			if (response.status !== 200 || (await response.arrayBuffer()).byteLength !== lanBytes)
				throw new Error('内网下载未完成，请重试。');
		} else if (response.status !== 204) {
			throw new Error('内网上传未完成，请重试。');
		}
		return lanBytes * 8 / Math.max(performance.now() - start, 1) / 1000;
	} catch (error) {
		if (error.name === 'AbortError' || error instanceof TypeError)
			throw new Error('内网传输未完成，请检查设备与路由器的连接。');
		throw error;
	} finally {
		window.clearTimeout(timer);
	}
}

function internetError(code) {
	switch (code) {
	case 6: return '路由器无法解析测速节点，请检查 WAN 的 DNS。';
	case 7: return '路由器无法连接测速节点，请确认 WAN 已联网且有默认网关。';
	case 22: return '测速节点拒绝了请求，请稍后再试。';
	case 28: return '连接或传输超时，请确认路由器可访问 speed.cloudflare.com。';
	case 35: return '与测速节点的 HTTPS 握手失败。';
	case 60: return '无法验证测速节点的证书，请检查路由器的系统时间。';
	case 127: return '固件中的测速程序无法运行。';
	default: return '测速节点未返回有效结果，请检查 WAN 连接后重试。';
	}
}
