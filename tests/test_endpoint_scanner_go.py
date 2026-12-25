# SPDX-FileCopyrightText: 2026 Ashlesha T
# SPDX-License-Identifier: MIT
#
# This file is part of CogniRepo — https://github.com/ashlesh-t/cognirepo
# Licensed under MIT. See LICENSE file in repository root.

"""
#551 — the Go endpoint scanner missed gorilla/mux ``HandleFunc`` routes, failed on a
``prefix+"/path"`` argument, ignored ``.Methods(...)`` and reported ``r.Header.Get("referer")``
as a ``GET referer`` route.
"""
from __future__ import annotations

from intelligence.indexer.endpoint_scanner import _scan_go


def _routes(src: str) -> list[tuple[str, str, str]]:
    return [(e["method"], e["path_pattern"], e["function"]) for e in _scan_go(src, "handlers.go")]


def test_issue_example():
    src = (
        'r.HandleFunc(baseUrl+"/cart", svc.addToCartHandler).Methods(http.MethodPost)\n'
        'r.HandleFunc("/logout", svc.logoutHandler)\n'
        'ref := r.Header.Get("referer")\n'
    )
    assert _routes(src) == [
        ("POST", "/cart", "addToCartHandler"),
        ("ANY", "/logout", "logoutHandler"),
    ]


def test_methods_with_several_verbs_and_string_literals():
    src = 'r.HandleFunc("/product/{id}", svc.productHandler).Methods(http.MethodGet, "head")\n'
    assert _routes(src) == [
        ("GET", "/product/{id}", "productHandler"),
        ("HEAD", "/product/{id}", "productHandler"),
    ]


def test_chained_prefix_is_dropped():
    src = 'r.HandleFunc(base + api + "/v1/items", h.list).Methods("GET")\n'
    assert _routes(src) == [("GET", "/v1/items", "list")]


def test_handle_without_methods_is_any():
    assert _routes('mux.Handle("/static/", fs)\n') == [("ANY", "/static/", "fs")]


def test_non_path_string_arguments_are_ignored():
    src = (
        'v := r.Header.Get("referer")\n'
        'q := req.URL.Query().Get("page")\n'
        'c.Get("user-id")\n'
        'os.Getenv("PORT")\n'
    )
    assert _routes(src) == []


def test_verb_routers_still_work():
    src = (
        'router.GET("/health", healthHandler)\n'
        'e.POST("/orders", createOrder)\n'
        'r.Get("/users/{id}", getUser)\n'
    )
    assert _routes(src) == [
        ("GET", "/health", "healthHandler"),
        ("POST", "/orders", "createOrder"),
        ("GET", "/users/{id}", "getUser"),
    ]


def test_gin_middleware_before_the_handler_is_skipped():
    src = (
        'r.GET("/admin", AuthRequired(), adminHandler)\n'
        'authorized.POST("/login", gin.BasicAuth(accounts), h.Login)\n'
    )
    assert _routes(src) == [
        ("GET", "/admin", "adminHandler"),
        ("POST", "/login", "Login"),
    ]


def test_wrapper_calls_are_unwrapped():
    src = (
        'mux.Handle("/x", http.HandlerFunc(foo))\n'
        'mux.Handle("/y", logging(auth(http.HandlerFunc(svc.bar))))\n'
        'mux.Handle("/static/", http.StripPrefix("/static/", fs))\n'
        'r.Handle("/api", &apiHandler{db: db})\n'
    )
    assert _routes(src) == [
        ("ANY", "/x", "foo"),
        ("ANY", "/y", "bar"),
        ("ANY", "/static/", "fs"),
        ("ANY", "/api", "apiHandler"),
    ]


def test_inline_func_literals_are_unknown():
    src = (
        'r.HandleFunc("/robots.txt", func(w http.ResponseWriter, _ *http.Request) {\n'
        '    fmt.Fprint(w, "User-agent: *")\n'
        '})\n'
        'router.GET("/ping", func(c *gin.Context) { c.String(200, "pong") })\n'
    )
    assert _routes(src) == [
        ("ANY", "/robots.txt", "unknown"),
        ("GET", "/ping", "unknown"),
    ]


def test_go_122_method_patterns():
    src = (
        'mux.HandleFunc("POST /cart", svc.addToCart)\n'
        'mux.Handle("GET /users/{id}", http.HandlerFunc(getUser))\n'
        'mux.HandleFunc("/healthz", health)\n'
    )
    assert _routes(src) == [
        ("POST", "/cart", "addToCart"),
        ("GET", "/users/{id}", "getUser"),
        ("ANY", "/healthz", "health"),
    ]


def test_echo_handler_comes_before_route_middleware():
    src = (
        'import "github.com/labstack/echo/v4"\n'
        'e.GET("/admin", adminHandler, AuthRequired())\n'
        'g.POST("/orders", h.CreateOrder, middleware.Logger(), audit)\n'
    )
    routes = _scan_go(src, "routes.go")
    assert [(e["method"], e["path_pattern"], e["function"]) for e in routes] == [
        ("GET", "/admin", "adminHandler"),
        ("POST", "/orders", "CreateOrder"),
    ]
    assert {e["framework"] for e in routes} == {"echo"}


def test_handler_factories_name_the_factory_not_its_dependency():
    src = (
        'r.HandleFunc("/users", listUsers(db)).Methods("GET")\n'
        'r.GET("/x", h.List(cfg))\n'
        'mux.Handle("/metrics", promhttp.Handler())\n'
        'mux.Handle("/slow", http.TimeoutHandler(slowHandler, 2*time.Second, "timeout"))\n'
        'mux.Handle("/auth", auth(&apiHandler{db: db}))\n'
    )
    assert _routes(src) == [
        ("GET", "/users", "listUsers"),
        ("GET", "/x", "List"),
        ("ANY", "/metrics", "Handler"),
        ("ANY", "/slow", "slowHandler"),
        ("ANY", "/auth", "apiHandler"),
    ]
