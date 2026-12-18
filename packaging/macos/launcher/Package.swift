// swift-tools-version:5.9
import PackageDescription

let package = Package(
    name: "MinusPod",
    platforms: [.macOS(.v14)],
    targets: [
        .executableTarget(name: "MinusPod", path: "Sources/MinusPod")
    ],
    swiftLanguageVersions: [.v5]
)
