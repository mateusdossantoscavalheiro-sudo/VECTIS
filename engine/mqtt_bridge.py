"""Optional MQTT bridge prepared for VIGILIA (load-shed commands) and future NEXUS."""

from __future__ import annotations

import json
import logging
import os
import uuid
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger("vectis.mqtt")

TOPIC_PREFIX = "uns/viraldi_stamping/vectis"


def build_loadshed_payload(
    window_id: str,
    asset_id: str,
    action: str,
    reason: str,
    projected_kw: float,
    contract_limit_kw: float,
    kw_relieved: float,
) -> dict[str, Any]:
    """Build standard MQTT load-shed event contract for VIGILIA and future NEXUS."""
    return {
        "timestamp": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "source": "VECTIS_EMS_v1",
        "window_id": window_id,
        "asset_id": asset_id,
        "action": action.upper(),
        "reason": reason,
        "projected_kw": round(projected_kw, 2),
        "contract_limit_kw": round(contract_limit_kw, 2),
        "kw_relieved": round(kw_relieved, 2),
    }


class MqttBridge:
    """Lightweight MQTT publisher that gracefully no-ops when disabled or disconnected."""

    def __init__(self) -> None:
        self.enabled = os.getenv("VECTIS_MQTT_ENABLED", "false").lower() == "true"
        self.host = os.getenv("VECTIS_MQTT_HOST", "localhost")
        self.port = int(os.getenv("VECTIS_MQTT_PORT", "1883"))
        self.user = os.getenv("VECTIS_MQTT_USER", "").strip()
        self.password = os.getenv("VECTIS_MQTT_PASSWORD", "").strip()
        self._client: Any = None
        self.connected = False

    def connect(self) -> bool:
        """Connect to the MQTT broker if enabled."""
        if not self.enabled:
            logger.info("MQTT bridge disabled (VECTIS_MQTT_ENABLED=false).")
            return False
        try:
            import paho.mqtt.client as mqtt  # type: ignore

            client_id = f"vectis_ems_{uuid.uuid4().hex[:8]}"
            if hasattr(mqtt, "CallbackAPIVersion"):
                client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=client_id)
            else:
                client = mqtt.Client(client_id=client_id)

            # Set credentials only when both user and password are provided
            # (allows anonymous public brokers like broker.hivemq.com).
            if self.user and self.password:
                client.username_pw_set(self.user, self.password)

            def _on_connect(_c, _u, _f, reason_code, *_args):
                self.connected = (reason_code == 0)
                logger.info("MQTT connected=%s (rc=%s) %s:%s", self.connected, reason_code, self.host, self.port)

            def _on_disconnect(_c, _u, *_args):
                self.connected = False

            client.on_connect = _on_connect
            client.on_disconnect = _on_disconnect
            client.connect(self.host, self.port, keepalive=60)
            client.loop_start()
            self._client = client
            self.connected = True
            logger.info("Connected to MQTT broker at %s:%s (client_id=%s)", self.host, self.port, client_id)
            return True
        except Exception as exc:
            logger.warning("MQTT connection failed (%s); continuing without MQTT.", exc)
            self._client = None
            self.connected = False
            return False

    def publish_loadshed(self, payload: dict[str, Any]) -> bool:
        """Publish a load-shed event to uns/viraldi_stamping/vectis/loadshed/{asset_id}."""
        if self._client is None:
            return False
        asset_id = payload.get("asset_id", "unknown")
        topic = f"{TOPIC_PREFIX}/loadshed/{asset_id}"
        info = self._client.publish(topic, json.dumps(payload), qos=1)
        logger.info("Published MQTT %s -> %s (mid=%s)", payload.get("action"), topic, getattr(info, "mid", "?"))
        return True

    def publish_meter(self, asset_id: str, reading: dict[str, Any]) -> None:
        """Publish a meter telemetry snapshot."""
        if self._client is None:
            return
        topic = f"{TOPIC_PREFIX}/meter/{asset_id}"
        self._client.publish(topic, json.dumps(reading), qos=0)

    def disconnect(self) -> None:
        if self._client is not None:
            self._client.loop_stop()
            self._client.disconnect()
            self._client = None
            self.connected = False
