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
