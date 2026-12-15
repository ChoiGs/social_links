// 음성 파일을 이 Mac 안에서 받아쓴다: xcrun swift transcribe.swift 파일...
// 파일마다 받아쓴 글을 한 줄씩 출력한다.
import AVFoundation
import Speech

for path in CommandLine.arguments.dropFirst() {
    let transcriber = SpeechTranscriber(locale: Locale(identifier: "ko-KR"), preset: .transcription)
    // 한국어 음성 인식 모델이 없는 Mac이면 먼저 받는다. 이미 있으면 nil이다.
    if let request = try await AssetInventory.assetInstallationRequest(supporting: [transcriber]) {
        try await request.downloadAndInstall()
    }
    let analyzer = SpeechAnalyzer(modules: [transcriber])
    let file = try AVAudioFile(forReading: URL(fileURLWithPath: path))
    async let text = transcriber.results.reduce(into: "") { $0 += String($1.text.characters) }
    if let last = try await analyzer.analyzeSequence(from: file) {
        try await analyzer.finalizeAndFinish(through: last)
    } else {
        await analyzer.cancelAndFinishNow()
    }
    print(try await text.split(whereSeparator: \.isNewline).joined(separator: " "))
}
