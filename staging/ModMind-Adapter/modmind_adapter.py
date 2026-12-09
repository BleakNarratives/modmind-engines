"""
[DNA_TAG]
ORIGIN: Moto4_A9
PILLAR: valet_concierge
PATH: modmind_adapter.py
LAST_SYNC: 2026-08-02T01:13:01Z
[/DNA_TAG]
"""
import sqlite3
import datetime
import os
import sys

# Setup path for DataLoom integration
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), './Loom')))
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), './Syntax-AI-Unified')))

from loom_core import DataLoom
from syntax_ai.fiber.fiber_core import DataFiber

class ModMindAdapter:
    """
    Adapter for ModMind anomaly and FEP event recording.
    Now weaves events into the DataLoom for forensic observability.
    """
    def __init__(self, db_path='./hotseat/memory.db'):
        self.db_path = db_path
        self.loom = DataLoom()

    def log_anomaly(self, event_type, description, metadata=""):
        """Records an AnomalyPeriod or FEP occurrence to the database and looms it."""
        timestamp = datetime.datetime.now().isoformat()
        
        # 1. Log to DB for persistence
        try:
            conn = sqlite3.connect(self.db_path)
            cursor = conn.cursor()
            cursor.execute(
                "INSERT INTO anomaly_log (timestamp, event_type, description, metadata) VALUES (?, ?, ?, ?)",
                (timestamp, event_type, description, metadata)
            )
            conn.commit()
            conn.close()
        except Exception as e:
            return {"status": "error", "message": f"DB Log failed: {str(e)}"}
            
        # 2. Weave into Loom for forensic correlation
        fiber_data = f"[{event_type}] {description} | {metadata}"
        fiber = DataFiber(fiber_data, "modmind")
        self.loom.add_fiber(fiber)
        
        return {"status": "success", "timestamp": timestamp, "loom_hash": self.loom.collective_hash[:16]}

modmind = ModMindAdapter()
