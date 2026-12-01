import EventKit
import Foundation

struct CalendarSyncResult {
    let ok: Bool
    let status: String
    let calendarCount: Int
    let reminderCount: Int
    let calendarTruncated: Int
    let reminderTruncated: Int
    let created: Int
    let existing: Int
    let calendarAuthorized: Bool
    let remindersAuthorized: Bool
    let privacyTier: String
    let note: String

    func toDictionary() -> [String: Any] {
        [
            "ok": ok,
            "status": status,
            "calendarCount": calendarCount,
            "reminderCount": reminderCount,
            "calendarTruncated": calendarTruncated,
            "reminderTruncated": reminderTruncated,
            "created": created,
            "existing": existing,
            "calendarAuthorized": calendarAuthorized,
            "remindersAuthorized": remindersAuthorized,
            "privacyTier": privacyTier,
            "note": note,
        ]
    }
}

/// Strictly read-only native macOS EventKit collector for Apple Calendar & Reminders (`calendar.local`).
/// Defaults to `local_only` so OS read permission never silently grants Agent visibility.
final class NativeCalendarSensor {
    private static let maxCalendarEvents = 500
    private static let maxReminders = 250

    private let engine: EngineManager
    private let isPaused: () -> Bool
    private let store = EKEventStore()
    private let isoFormatter: ISO8601DateFormatter
    private let localDateFormatter: DateFormatter

    init(engine: EngineManager, isPaused: @escaping () -> Bool = { false }) {
        self.engine = engine
        self.isPaused = isPaused
        let fmt = ISO8601DateFormatter()
        fmt.formatOptions = [.withInternetDateTime]
        self.isoFormatter = fmt
        let df = DateFormatter()
        df.dateFormat = "yyyy-MM-dd"
        df.timeZone = TimeZone.current
        self.localDateFormatter = df
    }

    func requestCalendarAccess(promptIfNeeded: Bool) async -> Bool {
        let status = EKEventStore.authorizationStatus(for: .event)
        if PermissionsManager.isAuthorized(status) {
            return true
        }
        guard promptIfNeeded, status == .notDetermined else {
            return false
        }
        do {
            let granted = try await store.requestFullAccessToEvents()
            if granted {
                store.reset()
            }
            return granted
        } catch {
            return false
        }
    }

    func requestRemindersAccess(promptIfNeeded: Bool) async -> Bool {
        let status = EKEventStore.authorizationStatus(for: .reminder)
        if PermissionsManager.isAuthorized(status) {
            return true
        }
        guard promptIfNeeded, status == .notDetermined else {
            return false
        }
        do {
            let granted = try await store.requestFullAccessToReminders()
            if granted {
                store.reset()
            }
            return granted
        } catch {
            return false
        }
    }

    func syncNow(
        daysBack: Int = 30,
        daysAhead: Int = 14,
        includeReminders: Bool = true,
        promptIfNeeded: Bool = true,
        defaultPrivacyTier: String = "local_only"
    ) async -> CalendarSyncResult {
        let effectiveTier = (defaultPrivacyTier == "shareable") ? "shareable" : "local_only"
        let calStatusNow = PermissionsManager.isAuthorized(EKEventStore.authorizationStatus(for: .event))
        let remStatusNow = PermissionsManager.isAuthorized(EKEventStore.authorizationStatus(for: .reminder))

        if isPaused() {
            return CalendarSyncResult(
                ok: false,
                status: "privacy_paused",
                calendarCount: 0,
                reminderCount: 0,
                calendarTruncated: 0,
                reminderTruncated: 0,
                created: 0,
                existing: 0,
                calendarAuthorized: calStatusNow,
                remindersAuthorized: remStatusNow,
                privacyTier: effectiveTier,
                note: "当前处于隐私暂停期间，已跳过日历与提醒同步"
            )
        }

        let calOK = await requestCalendarAccess(promptIfNeeded: promptIfNeeded)
        let remOK = includeReminders
            ? await requestRemindersAccess(promptIfNeeded: promptIfNeeded)
            : PermissionsManager.isAuthorized(EKEventStore.authorizationStatus(for: .reminder))

        if !calOK && !(includeReminders && remOK) {
            let calState = PermissionsManager.authStateLabel(EKEventStore.authorizationStatus(for: .event))
            let hint: String
            if calState == "write_only" {
                hint = "当前仅为「仅添加日程」权限，请在 系统设置 → 隐私与安全性 → 日历 中将 Raw Memory 改为「完全访问」"
            } else {
                hint = "尚未授予 Raw Memory 日历只读权限，请在 系统设置 → 隐私与安全性 → 日历 中开启 Raw Memory"
            }
            return CalendarSyncResult(
                ok: false,
                status: "permission_denied",
                calendarCount: 0,
                reminderCount: 0,
                calendarTruncated: 0,
                reminderTruncated: 0,
                created: 0,
                existing: 0,
                calendarAuthorized: calOK,
                remindersAuthorized: remOK,
                privacyTier: effectiveTier,
                note: hint
            )
        }

        var rawEvents: [[String: Any]] = []
        var calCount = 0
        var calTruncated = 0
        var remCount = 0
        var remTruncated = 0

        if calOK {
            let (calPayloads, trunc) = fetchCalendarEvents(
                daysBack: daysBack,
                daysAhead: daysAhead,
                privacyTier: effectiveTier
            )
            calCount = calPayloads.count
            calTruncated = trunc
            rawEvents.append(contentsOf: calPayloads)
        }

        if includeReminders && remOK {
            let (remPayloads, trunc) = await fetchIncompleteReminders(privacyTier: effectiveTier)
            remCount = remPayloads.count
            remTruncated = trunc
            rawEvents.append(contentsOf: remPayloads)
        }

        if rawEvents.isEmpty {
            let note = "原生 EventKit 扫描完成：近 \(daysBack) 天至未来 \(daysAhead) 天内暂无日程或待办提醒"
            return CalendarSyncResult(
                ok: true,
                status: "ok",
                calendarCount: calCount,
                reminderCount: remCount,
                calendarTruncated: calTruncated,
                reminderTruncated: remTruncated,
                created: 0,
                existing: 0,
                calendarAuthorized: calOK,
                remindersAuthorized: remOK,
                privacyTier: effectiveTier,
                note: note
            )
        }

        let ingest = await engine.ingestBatchWithStats(rawEvents, chunkSize: 100)
        if !ingest.ok {
            return CalendarSyncResult(
                ok: false,
                status: "engine_error",
                calendarCount: calCount,
                reminderCount: remCount,
                calendarTruncated: calTruncated,
                reminderTruncated: remTruncated,
                created: ingest.created,
                existing: ingest.existing,
                calendarAuthorized: calOK,
                remindersAuthorized: remOK,
                privacyTier: effectiveTier,
                note: "已读取 \(calCount) 条日程 / \(remCount) 条提醒，但写入本地引擎失败（请确认 :\(engine.port) 在线）"
            )
        }

        var truncParts: [String] = []
        if calTruncated > 0 { truncParts.append("日程超上限略过 \(calTruncated) 条") }
        if remTruncated > 0 { truncParts.append("提醒超上限略过 \(remTruncated) 条") }
        let truncSuffix = truncParts.isEmpty ? "" : "（\(truncParts.joined(separator: "，"))）"
        let tierNote = effectiveTier == "local_only" ? " · 默认仅本机私密" : ""
        let note = "原生 EventKit 同步完成 · 读取 \(calCount) 条日程、\(remCount) 条提醒（新增 \(ingest.created) 条，已有 \(ingest.existing) 条）\(tierNote)\(truncSuffix)"
        return CalendarSyncResult(
            ok: true,
            status: "ok",
            calendarCount: calCount,
            reminderCount: remCount,
            calendarTruncated: calTruncated,
            reminderTruncated: remTruncated,
            created: ingest.created,
            existing: ingest.existing,
            calendarAuthorized: calOK,
            remindersAuthorized: remOK,
            privacyTier: effectiveTier,
            note: note
        )
    }

    private func fetchCalendarEvents(daysBack: Int, daysAhead: Int, privacyTier: String) -> ([[String: Any]], Int) {
        let clampedBack = max(1, min(365, daysBack))
        let clampedAhead = max(1, min(180, daysAhead))
        let now = Date()
        let startDate = Calendar.current.date(byAdding: .day, value: -clampedBack, to: now)
            ?? now.addingTimeInterval(TimeInterval(-clampedBack) * 86400.0)
        let endDate = Calendar.current.date(byAdding: .day, value: clampedAhead, to: now)
            ?? now.addingTimeInterval(TimeInterval(clampedAhead) * 86400.0)

        let predicate = store.predicateForEvents(withStart: startDate, end: endDate, calendars: nil)
        let sorted = store.events(matching: predicate).sorted { $0.startDate > $1.startDate }
        let truncated = max(0, sorted.count - Self.maxCalendarEvents)
        let matched = sorted.prefix(Self.maxCalendarEvents)

        let deviceID = EngineManager.defaultDeviceID()
        let tzID = TimeZone.current.identifier
        var out: [[String: Any]] = []
        out.reserveCapacity(matched.count)

        for ev in matched {
            let summary = (ev.title ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let notes = (ev.notes ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let loc = (ev.location ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            if summary.isEmpty && notes.isEmpty {
                continue
            }

            let tStart = Int64(ev.startDate.timeIntervalSince1970 * 1000.0)
            let tEnd = Int64(ev.endDate.timeIntervalSince1970 * 1000.0)
            let rawCalName = ev.calendar?.title.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            let calName = rawCalName.isEmpty ? "Calendar" : rawCalName

            let rawUID = (ev.calendarItemExternalIdentifier ?? ev.eventIdentifier ?? "")
                .trimmingCharacters(in: .whitespacesAndNewlines)
            let uid = rawUID.isEmpty
                ? EngineManager.sha256Prefix("\(calName)|\(summary)|\(tStart)", length: 24)
                : rawUID

            var lines: [String] = []
            if !summary.isEmpty { lines.append(summary) }
            if ev.isAllDay { lines.append("全天日程") }
            if !loc.isEmpty { lines.append("Location: \(loc)") }
            if !notes.isEmpty { lines.append(notes) }

            var prov: [String: Any] = [
                "connector": "rawmemory-native-eventkit",
                "source_id": "cal:\(uid):\(tStart)",
            ]
            if let urlStr = ev.url?.absoluteString, !urlStr.isEmpty {
                prov["locator"] = urlStr
            }

            var ctx: [String: Any] = [
                "calendar": calName,
                "location": loc,
                "all_day": ev.isAllDay,
                "time_zone": ev.timeZone?.identifier ?? tzID,
                "status": eventStatusString(ev.status),
                "backend": "macos_native_eventkit",
            ]
            if ev.isAllDay {
                ctx["start_local_date"] = localDateFormatter.string(from: ev.startDate)
                ctx["end_local_date"] = localDateFormatter.string(from: ev.endDate)
            }

            let payload: [String: Any] = [
                "source": "calendar.local",
                "kind": "calendar_event",
                "t_start": tStart,
                "t_end": max(tStart, tEnd),
                "actor": "owner",
                "device_id": deviceID,
                "project": calName,
                "content": [
                    "title": String((summary.isEmpty ? "Calendar Event" : summary).prefix(240)),
                    "text": lines.joined(separator: "\n\n"),
                    "tags": ["calendar", calName],
                ],
                "context": ctx,
                "provenance": prov,
                "privacy": [
                    "tier": privacyTier,
                ],
            ]
            out.append(payload)
        }
        return (out, truncated)
    }

    private func fetchIncompleteReminders(privacyTier: String) async -> ([[String: Any]], Int) {
        let predicate = store.predicateForIncompleteReminders(
            withDueDateStarting: nil,
            ending: nil,
            calendars: nil
        )
        let reminders: [EKReminder] = await withCheckedContinuation { cont in
            store.fetchReminders(matching: predicate) { items in
                cont.resume(returning: items ?? [])
            }
        }
        let truncated = max(0, reminders.count - Self.maxReminders)

        let deviceID = EngineManager.defaultDeviceID()
        let nowMs = Int64(Date().timeIntervalSince1970 * 1000.0)
        var out: [[String: Any]] = []
        out.reserveCapacity(min(reminders.count, Self.maxReminders))

        for rem in reminders.prefix(Self.maxReminders) {
            let name = (rem.title ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            let body = (rem.notes ?? "").trimmingCharacters(in: .whitespacesAndNewlines)
            if name.isEmpty && body.isEmpty {
                continue
            }
            let rawList = rem.calendar?.title.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
            let listName = rawList.isEmpty ? "Reminders" : rawList

            let dueDate = rem.dueDateComponents?.date
            let createdDate = rem.creationDate
            let tStart = Int64((dueDate ?? createdDate ?? Date()).timeIntervalSince1970 * 1000.0)
            let dueIso = dueDate.map { isoFormatter.string(from: $0) } ?? ""

            let rawRID = (rem.calendarItemExternalIdentifier ?? rem.calendarItemIdentifier)
                .trimmingCharacters(in: .whitespacesAndNewlines)
            let rid = rawRID.isEmpty
                ? EngineManager.sha256Prefix("\(listName)|\(name)", length: 24)
                : rawRID

            var lines: [String] = []
            if !name.isEmpty { lines.append(name) }
            if !dueIso.isEmpty { lines.append("Due: \(dueIso)") }
            if !body.isEmpty { lines.append(body) }

            let payload: [String: Any] = [
                "source": "calendar.local",
                "kind": "reminder",
                "t_start": tStart > 0 ? tStart : nowMs,
                "actor": "owner",
                "device_id": deviceID,
                "project": listName,
                "content": [
                    "title": String((name.isEmpty ? "Reminder" : name).prefix(240)),
                    "text": lines.joined(separator: "\n\n"),
                    "tags": ["reminder", listName],
                ],
                "context": [
                    "list": listName,
                    "due": dueIso,
                    "has_due_date": dueDate != nil,
                    "completed": rem.isCompleted,
                    "priority": rem.priority,
                    "backend": "macos_native_eventkit",
                ],
                "provenance": [
                    "connector": "rawmemory-native-eventkit",
                    "source_id": "rem:\(rid)",
                ],
                "privacy": [
                    "tier": privacyTier,
                ],
            ]
            out.append(payload)
        }
        return (out, truncated)
    }

    private func eventStatusString(_ status: EKEventStatus) -> String {
        switch status {
        case .confirmed: return "confirmed"
        case .tentative: return "tentative"
        case .canceled: return "canceled"
        case .none: return "confirmed"
        @unknown default: return "confirmed"
        }
    }
}
