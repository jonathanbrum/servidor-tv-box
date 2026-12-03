/// <reference path="../pb_data/types.d.ts" />

// ============================================================================
// Central de Projetos (Hub) - PocketBase Hook
// Fornece API REST ultraleve para persistência dos projetos em hub_projetos.json
// Consumo: 0 MB de RAM adicional (executado dentro da VM Goja do PocketBase)
// ============================================================================

routerAdd("GET", "/api/hub/projetos", (e) => {
    try {
        let content = "";
        try {
            content = toString($os.readFile("/pb_data/hub_projetos.json"));
        } catch (_) {}

        if (!content || !content.trim()) {
            return e.json(200, { ok: true, data: [] });
        }
        return e.json(200, { ok: true, data: JSON.parse(content) });
    } catch (err) {
        return e.json(500, { ok: false, error: String(err) });
    }
});

routerAdd("POST", "/api/hub/projetos", (e) => {
    try {
        const info = e.requestInfo();
        const body = info.body || {};
        const projetos = body.projetos;

        if (!Array.isArray(projetos)) {
            return e.json(400, { ok: false, error: "Formato esperado: { projetos: [...] }" });
        }

        const jsonStr = JSON.stringify(projetos, null, 2);
        $os.writeFile("/pb_data/hub_projetos.json", jsonStr, 0o666);

        return e.json(200, {
            ok: true,
            message: "Lista de projetos salva com sucesso no servidor!"
        });
    } catch (err) {
        return e.json(500, { ok: false, error: String(err) });
    }
});

// ============================================================================
// Desligamento Seguro da TV Box (Proxy -> tvbox-remote-hub :1886)
// Executa exatamente a mesma rotina do botão Power do controle remoto:
// LED Vermelho (Standby) + Hook Tomada Tuya (90s) + sync/spin-down + poweroff
// ============================================================================

routerAdd("GET", "/api/hub/power/status", (e) => {
    try {
        const res = $http.send({
            url: "http://172.17.0.1:1886/api/power/status",
            method: "GET",
            timeout: 5
        });
        return e.json(res.statusCode || 200, res.json || { ok: false, error: "Sem resposta do serviço de controle remoto" });
    } catch (err) {
        return e.json(502, { ok: false, error: "Serviço de controle remoto indisponível: " + String(err) });
    }
});

routerAdd("POST", "/api/hub/power/shutdown", (e) => {
    try {
        const info = e.requestInfo();
        const body = info.body || {};
        const res = $http.send({
            url: "http://172.17.0.1:1886/api/power/shutdown",
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
            timeout: 8
        });
        return e.json(res.statusCode || 200, res.json || { ok: false, error: "Sem resposta do serviço de controle remoto" });
    } catch (err) {
        return e.json(502, { ok: false, error: "Falha ao comunicar com o controle remoto: " + String(err) });
    }
});

routerAdd("POST", "/api/hub/power/password", (e) => {
    try {
        const info = e.requestInfo();
        const body = info.body || {};
        const res = $http.send({
            url: "http://172.17.0.1:1886/api/power/password",
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify(body),
            timeout: 6
        });
        return e.json(res.statusCode || 200, res.json || { ok: false, error: "Sem resposta do serviço de controle remoto" });
    } catch (err) {
        return e.json(502, { ok: false, error: "Falha ao alterar senha: " + String(err) });
    }
});
