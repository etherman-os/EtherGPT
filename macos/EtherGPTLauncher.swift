import Cocoa

struct CommandResult {
    let status: Int32
    let output: String
}

func run(_ executable: String, _ arguments: [String]) -> CommandResult {
    let process = Process()
    let output = Pipe()
    process.executableURL = URL(fileURLWithPath: executable)
    process.arguments = arguments
    process.standardOutput = output
    process.standardError = output
    do {
        try process.run()
        process.waitUntilExit()
        let data = output.fileHandleForReading.readDataToEndOfFile()
        return CommandResult(
            status: process.terminationStatus,
            output: String(data: data, encoding: .utf8)?.trimmingCharacters(in: .whitespacesAndNewlines) ?? ""
        )
    } catch {
        return CommandResult(status: 1, output: error.localizedDescription)
    }
}

func fail(_ title: String, _ result: CommandResult) -> Never {
    NSApp.setActivationPolicy(.regular)
    NSApp.activate(ignoringOtherApps: true)
    let alert = NSAlert()
    alert.alertStyle = .critical
    alert.messageText = title
    alert.informativeText = result.output.isEmpty ? "Exit code \(result.status)" : result.output
    alert.runModal()
    exit(result.status == 0 ? 1 : result.status)
}

@main
struct EtherGPTLauncherApp {
    static func main() {
        let home = FileManager.default.homeDirectoryForCurrentUser.path
        let cli = "\(home)/.local/bin/ethergpt"
        let gatewayPlist = "\(home)/Library/LaunchAgents/org.ethergpt.gateway.plist"
        let menuPlist = "\(home)/Library/LaunchAgents/org.ethergpt.menu.plist"
        let domain = "gui/\(getuid())"
        let menuService = "\(domain)/org.ethergpt.menu"

        guard FileManager.default.isExecutableFile(atPath: cli) else {
            fail("EtherGPT command not found", CommandResult(status: 1, output: cli))
        }
        guard FileManager.default.fileExists(atPath: menuPlist) else {
            fail("EtherGPT menu is not installed", CommandResult(status: 1, output: menuPlist))
        }

        let gateway: CommandResult
        if FileManager.default.fileExists(atPath: gatewayPlist) {
            gateway = run(cli, ["service", "enable"])
        } else {
            gateway = run(cli, ["service", "install", "--scope", "user"])
        }
        if gateway.status != 0 { fail("Could not start EtherGPT gateway", gateway) }

        let enabled = run("/bin/launchctl", ["enable", menuService])
        if enabled.status != 0 { fail("Could not enable EtherGPT menu", enabled) }

        let loaded = run("/bin/launchctl", ["print", menuService]).status == 0
        for step in menuLaunchPlan(isLoaded: loaded) {
            switch step {
            case .bootstrap:
                let result = run("/bin/launchctl", ["bootstrap", domain, menuPlist])
                if result.status != 0 { fail("Could not load EtherGPT menu", result) }
            case .kickstart:
                let result = run("/bin/launchctl", ["kickstart", "-k", menuService])
                if result.status != 0 { fail("Could not start EtherGPT menu", result) }
            }
        }

        func setupRequired() -> Bool? {
            guard let url = URL(string: "http://127.0.0.1:8766/readyz"),
                  let data = try? Data(contentsOf: url),
                  let payload = try? JSONSerialization.jsonObject(with: data) as? [String: Any],
                  let complete = payload["setup_complete"] as? Bool else { return nil }
            return !complete
        }

        for _ in 0..<40 {
            if setupRequired() != nil {
                NSWorkspace.shared.open(URL(string: "http://127.0.0.1:8766/ui")!)
                return
            }
            Thread.sleep(forTimeInterval: 0.25)
        }
        fail("EtherGPT is still starting", CommandResult(status: 1, output: "Check the menu bar or open the gateway logs in ~/Library/Logs/EtherGPT."))
    }
}
