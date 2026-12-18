# -*- coding: utf-8 -*-
"""Route giao diện Web Admin Dashboard (/admin)."""
from __future__ import annotations

from flask import Blueprint, redirect, render_template


def create_admin_ui_blueprint() -> Blueprint:
    bp = Blueprint(
        "admin_ui",
        __name__,
        template_folder="templates",
        static_folder="static",
        static_url_path="/admin/static",
    )

    @bp.route("/")
    def index():
        return redirect("/admin")

    @bp.route("/admin")
    def admin_dashboard():
        return render_template("admin.html")

    return bp
