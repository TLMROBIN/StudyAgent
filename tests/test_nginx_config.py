import re
from pathlib import Path


def test_nginx_serves_studyagent_prefixed_assets_without_spa_fallback() -> None:
    config = Path("nginx/nginx.conf").read_text(encoding="utf-8")

    assert "location /studyagent/assets/" in config
    prefixed_assets_block = config.split("location /studyagent/assets/", 1)[1].split("location", 1)[0]

    assert "alias /usr/share/nginx/html/assets/" in prefixed_assets_block
    assert "try_files $uri =404;" in prefixed_assets_block
    assert "/index.html" not in prefixed_assets_block


def test_nginx_limits_stream_connections_per_real_client_behind_school_gateway() -> None:
    config = Path("nginx/nginx.conf").read_text(encoding="utf-8")

    assert "set_real_ip_from 10.50.159.62;" in config
    assert "real_ip_header X-Forwarded-For;" in config
    assert "real_ip_recursive on;" in config
    assert config.index("real_ip_header X-Forwarded-For;") < config.index(
        "limit_conn_zone $binary_remote_addr zone=perip:10m;",
    )
    assert "limit_conn perip 2;" in config


def test_integration_proxy_preserves_public_authority_including_port() -> None:
    config = Path("nginx/nginx.conf").read_text(encoding="utf-8")
    mapping = config.split("map $uri $studyagent_api_host {", 1)[1].split("}", 1)[0]
    assert "default $host;" in mapping
    assert "~^/api/(integration/v1|chat/hints)/ $http_host;" in mapping
    api = config.split("location /api/ {", 1)[1].split("}", 1)[0]
    assert "proxy_set_header Host $studyagent_api_host;" in api
    assert "proxy_set_header X-Forwarded-Proto $campus_sso_proto;" in api


def test_internal_tls_only_forwards_signed_handoffs_from_school_gateway() -> None:
    config = Path("nginx/internal-tls.conf").read_text(encoding="utf-8")
    assert "listen 9443 ssl;" in config
    assert config.index("allow 10.50.159.62;") < config.index("deny all;")
    assert "real_ip_header" not in config
    assert "access_log off;" in config
    assert "client_max_body_size 8m;" in config
    assert "location = /api/internal/v1/handoffs {" in config
    assert "if ($request_uri != /api/internal/v1/handoffs)" in config
    assert "if ($request_method != POST)" in config
    assert "if ($http_content_type != application/json)" in config
    assert "proxy_pass_request_headers off;" in config
    assert re.findall(r"proxy_set_header (\S+) (\S+);", config) == [
        ("Content-Type", "application/json"),
        ("X-Integration-From", "$http_x_integration_from"),
        ("X-Integration-To", "$http_x_integration_to"),
        ("X-Integration-Time", "$http_x_integration_time"),
        ("X-Integration-Nonce", "$http_x_integration_nonce"),
        ("X-Integration-Signature", "$http_x_integration_signature"),
    ]
    assert "proxy_next_upstream off;" in config
    assert config.count("proxy_pass ") == 1
    assert "proxy_pass http://127.0.0.1:8000;" in config
