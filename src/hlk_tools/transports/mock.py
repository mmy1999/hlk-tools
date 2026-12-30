"""In-memory mock HLK Controller backend for offline demos and unit testing."""

from __future__ import annotations

import copy
import datetime
import re
import uuid
from pathlib import Path
from typing import Any

from hlk_tools.errors import HLKError
from hlk_tools.transports.base import ControllerTransport, detect_risk_flags


class MockTransport(ControllerTransport):
    """Simulates a realistic multi-GPU Windows HLK Controller without external dependencies."""

    def __init__(self) -> None:
        self._controller_name = "MOCK-HLK-CTRL"
        self._hlk_version = "10.0.26100.8328-mock"
        self._pools: dict[str, dict[str, Any]] = {
            "Default Pool": {"path": "$\\Default Pool", "machines": ["NEW-SUT-01"]},
            "TestPool": {"path": "$\\TestPool", "machines": ["DESKTOP-MOCK-01"]},
            "hdr_test": {"path": "$\\hdr_test", "machines": ["SUT-INTEL-01", "SUT-NV-01"]},
        }
        self._machines: dict[str, dict[str, Any]] = {
            "NEW-SUT-01": {
                "name": "NEW-SUT-01",
                "pool": "Default Pool",
                "status": "NotReady",
                "os": "Windows 11 Client x64, version 25H2 Full",
                "os_edition": "Professional",
                "last_heartbeat": "2026-12-25T14:00:00Z",
                "available_targets": [
                    {
                        "name": "Mock Display Adapter",
                        "key": r"PCI\VEN_1234&DEV_5678\MOCK01",
                        "target_type": "Device",
                        "machine": "NEW-SUT-01",
                    }
                ],
            },
            "DESKTOP-MOCK-01": {
                "name": "DESKTOP-MOCK-01",
                "pool": "TestPool",
                "status": "Ready",
                "os": "Windows 11 Client x64, version 24H2 Full",
                "os_edition": "Professional",
                "last_heartbeat": "2026-12-25T14:20:00Z",
                "available_targets": [
                    {
                        "name": "Mock GPU",
                        "key": r"PCI\VEN_4C54&DEV_5000\4&MOCK&0&00E4",
                        "target_type": "Device",
                        "machine": "DESKTOP-MOCK-01",
                    },
                    {
                        "name": "Intel I225-V Ethernet",
                        "key": r"PCI\VEN_8086&DEV_15F3\4&MOCK&0&00E5",
                        "target_type": "Device",
                        "machine": "DESKTOP-MOCK-01",
                    },
                ],
            },
            "SUT-INTEL-01": {
                "name": "SUT-INTEL-01",
                "pool": "hdr_test",
                "status": "Ready",
                "os": "Windows 11 Client x64, version 25H2 Full",
                "os_edition": "Professional",
                "last_heartbeat": "2026-12-25T14:21:00Z",
                "available_targets": [
                    {
                        "name": "Intel(R) UHD Graphics 770",
                        "key": r"PCI\VEN_8086&DEV_4680\3&MOCK&0&10",
                        "target_type": "Device",
                        "machine": "SUT-INTEL-01",
                    }
                ],
            },
            "SUT-NV-01": {
                "name": "SUT-NV-01",
                "pool": "hdr_test",
                "status": "Ready",
                "os": "Windows 11 Client x64, version 25H2 Full",
                "os_edition": "Professional",
                "last_heartbeat": "2026-12-25T14:21:00Z",
                "available_targets": [
                    {
                        "name": "NVIDIA GeForce RTX 4060",
                        "key": r"PCI\VEN_10DE&DEV_2882\4&MOCK&0&0008",
                        "target_type": "Device",
                        "machine": "SUT-NV-01",
                    }
                ],
            },
        }
        self._playlists: dict[str, list[str]] = {
            r"C:\Playlists\codec_playlist.xml": ["test-h264-01", "test-hevc-01"],
            r"C:\Playlists\hdr_playlist.xml": ["test-hdr-01", "test-d3d12-01"],
        }
        self._mock_files: dict[str, bytes] = {}
        self._projects: dict[str, dict[str, Any]] = {
            "gpu_demo": {
                "name": "gpu_demo",
                "status": "NotRunning",
                "playlist_loaded": False,
                "playlist_path": None,
                "product_instances": [
                    {
                        "name": "Windows v10.0 Client x64 24H2 Full",
                        "pool": "TestPool",
                        "os": "Windows 11 Client x64, version 24H2 Full",
                        "targets": [
                            {
                                "name": "Mock GPU",
                                "key": r"PCI\VEN_4C54&DEV_5000\4&MOCK&0&00E4",
                                "target_type": "Device",
                                "machine": "DESKTOP-MOCK-01",
                                "is_ready": True,
                            }
                        ],
                    }
                ],
                "tests": [
                    {
                        "id": "test-d3d12-01",
                        "instance_id": "inst-d3d12-01",
                        "name": "D3D12 - Async Timing",
                        "description": "Validates D3D12 async compute queue timing accuracy.",
                        "status": "NotRun",
                        "execution_state": "NotRunning",
                        "estimated_runtime": "00:02:00",
                        "estimated_runtime_minutes": 2.0,
                        "test_type": "Automated",
                        "requires_special_config": False,
                        "are_filters_applied": False,
                        "targets": [
                            {
                                "name": "Mock GPU",
                                "key": r"PCI\VEN_4C54&DEV_5000\4&MOCK&0&00E4",
                                "machine": "DESKTOP-MOCK-01",
                            }
                        ],
                        "parameters": {},
                    },
                    {
                        "id": "test-h264-01",
                        "instance_id": "inst-h264-01",
                        "name": "H264 Encode Quality Miracast Test #1504",
                        "description": "Checks H264 hardware encoder quality for Miracast.",
                        "status": "Passed",
                        "execution_state": "NotRunning",
                        "estimated_runtime": "00:15:00",
                        "estimated_runtime_minutes": 15.0,
                        "test_type": "Automated",
                        "requires_special_config": False,
                        "are_filters_applied": False,
                        "targets": [
                            {
                                "name": "Mock GPU",
                                "key": r"PCI\VEN_4C54&DEV_5000\4&MOCK&0&00E4",
                                "machine": "DESKTOP-MOCK-01",
                            }
                        ],
                        "parameters": {"BitrateKbps": "8000"},
                    },
                    {
                        "id": "test-hevc-01",
                        "instance_id": "inst-hevc-01",
                        "name": "HEVC Decode Stress Test",
                        "description": "Validates HEVC hardware decoder stability.",
                        "status": "Failed",
                        "execution_state": "NotRunning",
                        "estimated_runtime": "00:25:00",
                        "estimated_runtime_minutes": 25.0,
                        "test_type": "Automated",
                        "requires_special_config": False,
                        "are_filters_applied": False,
                        "targets": [
                            {
                                "name": "Mock GPU",
                                "key": r"PCI\VEN_4C54&DEV_5000\4&MOCK&0&00E4",
                                "machine": "DESKTOP-MOCK-01",
                            }
                        ],
                        "parameters": {},
                    },
                    {
                        "id": "test-hdr-01",
                        "instance_id": "inst-hdr-01",
                        "name": "HDR - Color Space Metadata Validation",
                        "description": "Validates HDR10 metadata output on primary display.",
                        "status": "NotRun",
                        "execution_state": "NotRunning",
                        "estimated_runtime": "00:10:00",
                        "estimated_runtime_minutes": 10.0,
                        "test_type": "Automated",
                        "requires_special_config": True,
                        "are_filters_applied": False,
                        "targets": [
                            {
                                "name": "Mock GPU",
                                "key": r"PCI\VEN_4C54&DEV_5000\4&MOCK&0&00E4",
                                "machine": "DESKTOP-MOCK-01",
                            }
                        ],
                        "parameters": {"MonitorPort": "DP1"},
                    },
                    {
                        "id": "test-chaos-01",
                        "instance_id": "inst-chaos-01",
                        "name": "DF - Concurrent Hardware And Operating System (CHAOS) Test",
                        "description": "Long-running device fundamentals stress and sleep/PNP test.",
                        "status": "NotRun",
                        "execution_state": "NotRunning",
                        "estimated_runtime": "03:50:00",
                        "estimated_runtime_minutes": 230.0,
                        "test_type": "Automated",
                        "requires_special_config": False,
                        "are_filters_applied": False,
                        "targets": [
                            {
                                "name": "Mock GPU",
                                "key": r"PCI\VEN_4C54&DEV_5000\4&MOCK&0&00E4",
                                "machine": "DESKTOP-MOCK-01",
                            }
                        ],
                        "parameters": {},
                    },
                ],
                "results": [
                    {
                        "instance_id": "res-hevc-fail-01",
                        "test_id": "test-hevc-01",
                        "test_name": "HEVC Decode Stress Test",
                        "status": "Failed",
                        "machine": "DESKTOP-MOCK-01",
                        "target_name": "Mock GPU",
                        "target_key": r"PCI\VEN_4C54&DEV_5000\4&MOCK&0&00E4",
                        "schedule_time": "2026-12-25T13:00:00Z",
                        "start_time": "2026-12-25T13:00:15Z",
                        "completion_time": "2026-12-25T13:12:40Z",
                        "has_bugchecked": False,
                        "are_filters_applied": False,
                        "tasks": [
                            {
                                "name": "Run HEVC Stress Binary",
                                "status": "Failed",
                                "error_message": "DXGI_ERROR_DEVICE_HUNG (0x887A0006) during frame 4120",
                                "log_files": [r"\\MOCK-HLK-CTRL\HLKLogs\res-hevc-fail-01\hevc_stress.wtl"],
                            }
                        ],
                    }
                ],
            }
        }

    def request(self, action: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        params = params or {}
        handler = getattr(self, f"_op_{action}", None)
        if handler is None:
            raise HLKError("UNKNOWN_ACTION", f"MockTransport does not support action '{action}'.")
        return copy.deepcopy(handler(params))

    def upload_file(self, local_path: str, remote_path: str) -> dict[str, Any]:
        self._playlists.setdefault(remote_path, ["test-d3d12-01"])
        return {"local_path": local_path, "remote_path": remote_path, "bytes": 512, "mock": True}

    def download_file(self, remote_path: str, local_path: str) -> dict[str, Any]:
        dst = Path(local_path).expanduser().resolve()
        dst.parent.mkdir(parents=True, exist_ok=True)
        content = self._mock_files.get(remote_path)
        if content is None:
            raise HLKError("FILE_NOT_FOUND", f"Mock file not found: {remote_path}")
        dst.write_bytes(content)
        return {"remote_path": remote_path, "local_path": str(dst), "bytes": len(content), "mock": True}

    def close(self) -> None:
        return None

    # ---- Operations ----

    def _op_ping(self, _: dict[str, Any]) -> dict[str, Any]:
        return {
            "controller_name": self._controller_name,
            "hlk_version": self._hlk_version,
            "studio_dir": r"C:\Mock\HLK\Studio",
            "transport": "mock",
        }

    def _op_list_pools_and_machines(self, _: dict[str, Any]) -> dict[str, Any]:
        children = []
        for pname, pinfo in self._pools.items():
            machines = [
                {k: v for k, v in self._machines[m].items() if k != "available_targets"}
                for m in pinfo["machines"]
                if m in self._machines
            ]
            children.append(
                {
                    "name": pname,
                    "path": pinfo["path"],
                    "machine_count": len(machines),
                    "machines": machines,
                    "child_pools": [],
                }
            )
        return {
            "controller_name": self._controller_name,
            "root_pool": {
                "name": "$",
                "path": "$",
                "machine_count": 0,
                "machines": [],
                "child_pools": children,
            },
        }

    def _op_move_machine(self, p: dict[str, Any]) -> dict[str, Any]:
        mname = p["machine_name"]
        target_pool = p["target_pool"]
        if mname not in self._machines:
            raise HLKError("MACHINE_NOT_FOUND", f"Machine '{mname}' not found.")
        if target_pool not in self._pools:
            if p.get("create_pool_if_missing"):
                self._pools[target_pool] = {"path": f"$\\{target_pool}", "machines": []}
            else:
                raise HLKError(
                    "POOL_NOT_FOUND",
                    f"Pool '{target_pool}' not found.",
                    hint="Pass create_pool_if_missing=true to create the pool automatically.",
                )
        old_pool = self._machines[mname]["pool"]
        if mname in self._pools[old_pool]["machines"]:
            self._pools[old_pool]["machines"].remove(mname)
        self._pools[target_pool]["machines"].append(mname)
        self._machines[mname]["pool"] = target_pool
        return {"machine": mname, "from_pool": old_pool, "to_pool": target_pool}

    def _op_set_machine_status(self, p: dict[str, Any]) -> dict[str, Any]:
        mname = p["machine_name"]
        status = p["status"]
        if mname not in self._machines:
            raise HLKError("MACHINE_NOT_FOUND", f"Machine '{mname}' not found.")
        if status not in ("Ready", "NotReady"):
            raise HLKError("INVALID_STATUS", f"Unsupported machine status '{status}'. Use 'Ready' or 'NotReady'.")
        self._machines[mname]["status"] = status
        return {"machine": mname, "status": status}

    def _op_list_projects(self, _: dict[str, Any]) -> dict[str, Any]:
        items = []
        for proj in self._projects.values():
            items.append(
                {
                    "name": proj["name"],
                    "status": proj["status"],
                    "playlist_loaded": proj["playlist_loaded"],
                    "product_instance_count": len(proj["product_instances"]),
                }
            )
        return {"projects": items}

    def _op_create_project(self, p: dict[str, Any]) -> dict[str, Any]:
        name = p["project_name"]
        if name in self._projects:
            raise HLKError("PROJECT_EXISTS", f"Project '{name}' already exists.")
        self._projects[name] = {
            "name": name,
            "status": "NotRunning",
            "playlist_loaded": False,
            "playlist_path": None,
            "product_instances": [],
            "tests": [],
            "results": [],
        }
        return {"project_name": name, "created": True}

    def _op_delete_project(self, p: dict[str, Any]) -> dict[str, Any]:
        name = p["project_name"]
        if name not in self._projects:
            raise HLKError("PROJECT_NOT_FOUND", f"Project '{name}' not found.")
        del self._projects[name]
        return {"project_name": name, "deleted": True}

    def _op_list_available_targets(self, p: dict[str, Any]) -> dict[str, Any]:
        pool_name = p.get("pool_name")
        machine_name = p.get("machine_name")
        keyword = (p.get("keyword") or "").lower()
        target_type = (p.get("target_type") or "").lower()
        limit = int(p.get("limit") or 50)
        results = []
        for m in self._machines.values():
            if pool_name and m["pool"].lower() != pool_name.lower():
                continue
            if machine_name and m["name"].lower() != machine_name.lower():
                continue
            for t in m["available_targets"]:
                if target_type and t["target_type"].lower() != target_type:
                    continue
                if keyword and keyword not in t["name"].lower() and keyword not in t["key"].lower():
                    continue
                results.append(t)
        return {"total": len(results), "targets": results[:limit]}

    def _op_list_project_targets(self, p: dict[str, Any]) -> dict[str, Any]:
        proj = self._get_project(p["project_name"])
        targets = []
        for pi in proj["product_instances"]:
            for t in pi["targets"]:
                item = dict(t)
                item["product_instance"] = pi["name"]
                item["pool"] = pi["pool"]
                targets.append(item)
        return {"project_name": proj["name"], "targets": targets}

    def _op_add_target_to_project(self, p: dict[str, Any]) -> dict[str, Any]:
        proj = self._get_project(p["project_name"])
        mname = p["machine_name"]
        tkey = p["target_key"]
        if mname not in self._machines:
            raise HLKError("MACHINE_NOT_FOUND", f"Machine '{mname}' not found.")
        machine = self._machines[mname]
        found = next((t for t in machine["available_targets"] if t["key"] == tkey), None)
        if found is None:
            raise HLKError("TARGET_NOT_FOUND", f"Target '{tkey}' not found on machine '{mname}'.")
        pi_name = p.get("product_instance_name") or machine["os"]
        pi = next((x for x in proj["product_instances"] if x["name"] == pi_name), None)
        if pi is None:
            pi = {"name": pi_name, "pool": machine["pool"], "os": machine["os"], "targets": []}
            proj["product_instances"].append(pi)
        pi["targets"].append({**found, "is_ready": True})
        return {"project_name": proj["name"], "product_instance": pi_name, "target": found}

    def _op_list_playlists(self, _: dict[str, Any]) -> dict[str, Any]:
        return {
            "playlists": [{"path": path, "size_bytes": 1024} for path in sorted(self._playlists)]
        }

    def _op_load_playlist(self, p: dict[str, Any]) -> dict[str, Any]:
        proj = self._get_project(p["project_name"])
        path = p["playlist_path"]
        if path not in self._playlists:
            raise HLKError(
                "PLAYLIST_NOT_FOUND",
                f"Playlist file '{path}' not found on Controller.",
                hint="Call list_playlists to inspect available playlists or upload_playlist to transfer a local XML.",
            )
        proj["playlist_loaded"] = True
        proj["playlist_path"] = path
        matched = [t for t in proj["tests"] if t["id"] in self._playlists[path]]
        return {
            "project_name": proj["name"],
            "playlist_path": path,
            "playlist_loaded": True,
            "matched_test_count": len(matched),
        }

    def _op_unload_playlist(self, p: dict[str, Any]) -> dict[str, Any]:
        proj = self._get_project(p["project_name"])
        proj["playlist_loaded"] = False
        proj["playlist_path"] = None
        return {"project_name": proj["name"], "playlist_loaded": False}

    def _op_preview_playlist_matches(self, p: dict[str, Any]) -> dict[str, Any]:
        proj = self._get_project(p["project_name"])
        path = p["playlist_path"]
        if path not in self._playlists:
            raise HLKError("PLAYLIST_NOT_FOUND", f"Playlist '{path}' not found.")
        ids = set(self._playlists[path])
        matched = [t for t in proj["tests"] if t["id"] in ids]
        return {
            "project_name": proj["name"],
            "playlist_path": path,
            "total_matched": len(matched),
            "tests": matched[: int(p.get("limit") or 50)],
        }

    def _op_summarize_tests(self, p: dict[str, Any]) -> dict[str, Any]:
        proj = self._get_project(p["project_name"])
        by_status: dict[str, int] = {}
        by_category: dict[str, int] = {}
        by_machine: dict[str, int] = {}
        total_minutes = 0.0
        for t in proj["tests"]:
            by_status[t["status"]] = by_status.get(t["status"], 0) + 1
            cat = t["name"].split(" - ")[0].split(" ")[0]
            by_category[cat] = by_category.get(cat, 0) + 1
            total_minutes += float(t.get("estimated_runtime_minutes") or 0)
            for tgt in t.get("targets", []):
                m = tgt.get("machine", "unknown")
                by_machine[m] = by_machine.get(m, 0) + 1
        return {
            "project_name": proj["name"],
            "playlist_loaded": proj["playlist_loaded"],
            "total_tests": len(proj["tests"]),
            "total_estimated_minutes": round(total_minutes, 1),
            "by_status": by_status,
            "by_category": by_category,
            "by_machine": by_machine,
        }

    def _op_search_tests(self, p: dict[str, Any]) -> dict[str, Any]:
        proj = self._get_project(p["project_name"])
        query = p.get("query") or ""
        regex = re.compile(query, re.IGNORECASE) if query else None
        status = (p.get("status") or "").lower()
        machine = (p.get("machine_name") or "").lower()
        target_kw = (p.get("target_keyword") or "").lower()
        max_min = p.get("max_runtime_minutes")
        offset = int(p.get("offset") or 0)
        limit = int(p.get("limit") or 50)

        matched = []
        for t in proj["tests"]:
            if regex and not regex.search(t["name"]):
                continue
            if status and t["status"].lower() != status:
                continue
            if max_min is not None and float(t.get("estimated_runtime_minutes") or 0) > float(max_min):
                continue
            if machine and not any(x["machine"].lower() == machine for x in t.get("targets", [])):
                continue
            if target_kw and not any(
                target_kw in x["name"].lower() or target_kw in x["key"].lower()
                for x in t.get("targets", [])
            ):
                continue
            item = dict(t)
            item["risk_flags"] = detect_risk_flags(t["name"], t.get("estimated_runtime_minutes"))
            matched.append(item)

        return {
            "project_name": proj["name"],
            "total_matched": len(matched),
            "offset": offset,
            "limit": limit,
            "tests": matched[offset : offset + limit],
        }

    def _op_get_test_details(self, p: dict[str, Any]) -> dict[str, Any]:
        proj = self._get_project(p["project_name"])
        tid = p["test_id"]
        found = next(
            (t for t in proj["tests"] if t["id"] == tid or t.get("instance_id") == tid),
            None,
        )
        if found is None:
            raise HLKError("TEST_NOT_FOUND", f"Test '{tid}' not found in project '{proj['name']}'.")
        results = [r for r in proj["results"] if r["test_id"] == found["id"]]
        detail = dict(found)
        detail["risk_flags"] = detect_risk_flags(found["name"], found.get("estimated_runtime_minutes"))
        detail["recent_results"] = results
        return detail

    def _op_schedule_tests(self, p: dict[str, Any]) -> dict[str, Any]:
        proj = self._get_project(p["project_name"])
        test_ids: list[str] = p["test_ids"]
        machine_names: list[str] = p.get("machine_names") or []
        parameters: dict[str, str] = p.get("parameters") or {}
        dry_run = bool(p.get("dry_run", True))

        # Validate requested machines
        for m in machine_names:
            if m not in self._machines:
                raise HLKError("MACHINE_NOT_FOUND", f"Machine '{m}' not found.")
            if self._machines[m]["status"] != "Ready":
                raise HLKError(
                    "MACHINE_NOT_READY",
                    f"Machine '{m}' is currently '{self._machines[m]['status']}'.",
                    hint=f"Call set_machine_status(machine_name='{m}', status='Ready') before scheduling.",
                )

        selected = []
        missing = []
        for tid in test_ids:
            matches = [t for t in proj["tests"] if t["id"] == tid or t.get("instance_id") == tid]
            if not matches:
                missing.append(tid)
            else:
                selected.extend(matches)

        if missing:
            raise HLKError(
                "TEST_NOT_FOUND",
                f"Could not find test IDs: {', '.join(missing)}",
                hint="Use search_tests to get valid test id / instance_id values.",
            )

        total_min = sum(float(t.get("estimated_runtime_minutes") or 0) for t in selected)
        plan = [
            {
                "id": t["id"],
                "instance_id": t["instance_id"],
                "name": t["name"],
                "estimated_runtime_minutes": t["estimated_runtime_minutes"],
                "targets": t["targets"],
                "risk_flags": detect_risk_flags(t["name"], t["estimated_runtime_minutes"]),
            }
            for t in selected
        ]

        if dry_run:
            return {
                "dry_run": True,
                "project_name": proj["name"],
                "selected_count": len(plan),
                "total_estimated_minutes": round(total_min, 1),
                "machine_names": machine_names,
                "parameters": parameters,
                "tests": plan,
            }

        now = datetime.datetime.now(datetime.UTC).isoformat()
        scheduled = []
        for t in selected:
            if parameters:
                t["parameters"].update(parameters)
            t["status"] = "InQueue"
            t["execution_state"] = "Running"
            res_id = f"res-{uuid.uuid4().hex[:8]}"
            target = t["targets"][0] if t["targets"] else {"name": "", "key": "", "machine": ""}
            res = {
                "instance_id": res_id,
                "test_id": t["id"],
                "test_name": t["name"],
                "status": "InQueue",
                "machine": machine_names[0] if machine_names else target["machine"],
                "target_name": target["name"],
                "target_key": target["key"],
                "schedule_time": now,
                "start_time": None,
                "completion_time": None,
                "has_bugchecked": False,
                "are_filters_applied": False,
                "tasks": [],
            }
            proj["results"].append(res)
            scheduled.append({"test_id": t["id"], "test_name": t["name"], "result_id": res_id})

        proj["status"] = "Running"
        return {
            "dry_run": False,
            "project_name": proj["name"],
            "scheduled_count": len(scheduled),
            "scheduled": scheduled,
        }

    def _op_get_run_status(self, p: dict[str, Any]) -> dict[str, Any]:
        proj = self._get_project(p["project_name"])
        status_filter = (p.get("status") or "").lower()
        limit = int(p.get("limit") or 50)
        results = proj["results"]
        if status_filter:
            results = [r for r in results if r["status"].lower() == status_filter]
        counts: dict[str, int] = {}
        for r in proj["results"]:
            counts[r["status"]] = counts.get(r["status"], 0) + 1
        return {
            "project_name": proj["name"],
            "project_status": proj["status"],
            "counts": counts,
            "total_results": len(results),
            "results": results[:limit],
        }

    def _op_cancel_tests(self, p: dict[str, Any]) -> dict[str, Any]:
        proj = self._get_project(p["project_name"])
        ids = set(p.get("result_ids") or [])
        cancelled = []
        for r in proj["results"]:
            if r["status"] in ("InQueue", "Running") and (not ids or r["instance_id"] in ids or r["test_id"] in ids):
                r["status"] = "Canceled"
                cancelled.append(r["instance_id"])
                for t in proj["tests"]:
                    if t["id"] == r["test_id"]:
                        t["status"] = "Canceled"
                        t["execution_state"] = "NotRunning"
        proj["status"] = "NotRunning"
        return {"project_name": proj["name"], "cancelled_count": len(cancelled), "cancelled_result_ids": cancelled}

    def _op_get_failure_logs(self, p: dict[str, Any]) -> dict[str, Any]:
        proj = self._get_project(p["project_name"])
        rid = p.get("result_id")
        tid = p.get("test_id")
        matches = []
        for r in proj["results"]:
            if rid and r["instance_id"] != rid:
                continue
            if tid and r["test_id"] != tid:
                continue
            if not rid and not tid and r["status"] != "Failed":
                continue
            matches.append(
                {
                    "result_id": r["instance_id"],
                    "test_id": r["test_id"],
                    "test_name": r["test_name"],
                    "status": r["status"],
                    "machine": r["machine"],
                    "has_bugchecked": r["has_bugchecked"],
                    "tasks": r.get("tasks", []),
                }
            )
        return {"project_name": proj["name"], "failures": matches}

    def _op_extract_result_log(self, p: dict[str, Any]) -> dict[str, Any]:
        proj = self._get_project(p["project_name"])
        rid = p["result_id"]
        res = next((r for r in proj["results"] if r["instance_id"] == rid), None)
        if res is None:
            raise HLKError("RESULT_NOT_FOUND", f"TestResult '{rid}' not found in project '{proj['name']}'.")
        log_name = p.get("log_name") or "Te.wtl"
        remote_path = rf"C:\MockTemp\hlk_tools_logs\{rid}_{log_name}"
        sample_wtl = (
            '<?xml version="1.0" encoding="UTF-16" ?>\n'
            "<WTT-Logger>\n"
            '<RTI ID="1" Machine="DESKTOP-MOCK-01" ProcessName="TE.exe" BaseTime="2026:12:25 13:00:15:000" />\n'
            '<StartTest Title="HEVC::DecodeStress4K" />\n'
            '<Msg UserText="Initializing D3D11 video decoder device..." />\n'
            '<Msg UserText="Submitting frame 4120 to hardware queue" />\n'
            '<Error UserText="DXGI_ERROR_DEVICE_HUNG (0x887A0006) during frame 4120" '
            'ErrCode="0x887a0006" ErrType="HRESULT" File="hevc_stress.cpp" Line="284" />\n'
            '<EndTest Title="HEVC::DecodeStress4K" Result="Fail" />\n'
            '<PFRollup Total="1" Passed="0" Failed="1" Blocked="0" Warned="0" Skipped="0" />\n'
            "</WTT-Logger>\n"
        ).encode("utf-16")
        self._mock_files[remote_path] = sample_wtl
        return {
            "project_name": proj["name"],
            "result_id": rid,
            "test_name": res["test_name"],
            "result_status": res["status"],
            "log_name": log_name,
            "log_type": "Task",
            "task_name": "Run HEVC Stress Binary",
            "remote_path": remote_path,
            "size_bytes": len(sample_wtl),
            "available_logs": [{"name": "Te.wtl", "log_type": "Task", "task_name": "Run HEVC Stress Binary", "task_status": "Failed"}],
        }

    def _op_delete_temp_file(self, p: dict[str, Any]) -> dict[str, Any]:
        path = p["path"]
        self._mock_files.pop(path, None)
        return {"deleted": True, "path": path}

    def _op_export_hlkx(self, p: dict[str, Any]) -> dict[str, Any]:
        proj = self._get_project(p["project_name"])
        out_path = p["output_path"]
        if not out_path.lower().endswith(".hlkx"):
            out_path += ".hlkx"
        mode = (p.get("mode") or "full").lower()
        dry_run = bool(p.get("dry_run", False))
        test_ids = p.get("test_ids") or []
        result_ids = p.get("result_ids") or []
        if mode == "partial_tests" and not test_ids:
            raise HLKError("EMPTY_TEST_LIST", "test_ids is required when mode='partial_tests'.")
        if mode == "partial_results" and not result_ids:
            raise HLKError("EMPTY_RESULT_LIST", "result_ids is required when mode='partial_results'.")
        if dry_run:
            return {
                "dry_run": True,
                "project_name": proj["name"],
                "mode": mode,
                "output_path": out_path,
                "selected_tests": len(test_ids),
                "selected_results": len(result_ids),
            }
        payload = f"MOCK-HLKX:{proj['name']}:{mode}".encode()
        self._mock_files[out_path] = payload
        return {
            "dry_run": False,
            "project_name": proj["name"],
            "mode": mode,
            "output_path": out_path,
            "size_bytes": len(payload),
            "selected_tests": len(test_ids),
            "selected_results": len(result_ids),
        }

    def _get_project(self, name: str) -> dict[str, Any]:
        if name not in self._projects:
            raise HLKError(
                "PROJECT_NOT_FOUND",
                f"Project '{name}' not found.",
                hint=f"Available projects: {', '.join(sorted(self._projects))}",
            )
        return self._projects[name]
