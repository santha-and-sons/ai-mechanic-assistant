// AirPods mode's audio: one voice session that owns the microphone and the speaker for as long as
// the mode is on, so iOS keeps the app running with the screen locked (background audio).
//
// - Listening: Apple's speech recogniser on the microphone (AirPods over Bluetooth when connected),
//   one recognition request per turn, ended after a pause in speech.
// - Speaking: the iPhone's own voice, rendered into the same audio engine as the microphone so
//   voice processing can cancel it out of what is heard (the mechanic can say "stop" over it).
// - Short tones (made here, no sound files), the lock screen's Now Playing card, AirPods presses
//   (play/pause, double press = next, triple = back), and calls / AirPods out as events.
import AVFoundation
import ExpoModulesCore
import MediaPlayer
import Speech

struct ListenOptions: Record {
  @Field var mode: String = "question"       // "question" | "wake" | "barge": only labels the utterance
  @Field var terms: [String] = []            // contextualStrings: workshop words and the vehicle's
  @Field var silenceMs: Double = 1200        // a pause this long after words ends the turn
  @Field var timeoutMs: Double = 0           // no words at all for this long: an empty, timed-out turn (0 = never)
  @Field var onDevice: Bool = false          // recognise on the phone (no server limits; for wake / barge)
}

public class AirpodsModeModule: Module {
  private var voice: VoiceSession?

  public func definition() -> ModuleDefinition {
    Name("AirpodsMode")
    Events("onPartial", "onUtterance", "onSpoken", "onRemote", "onInterrupt", "onRoute", "onError", "onLog")

    AsyncFunction("requestPermissions") { (promise: Promise) in
      SFSpeechRecognizer.requestAuthorization { status in
        AVAudioSession.sharedInstance().requestRecordPermission { mic in
          promise.resolve(["speech": status == .authorized, "mic": mic])
        }
      }
    }

    AsyncFunction("start") { () throws -> [String: Any] in
      if self.voice == nil {
        self.voice = VoiceSession { [weak self] name, body in self?.sendEvent(name, body) }
      }
      return try self.voice!.start()
    }

    Function("stop") { self.voice?.stop(); self.voice = nil }
    Function("isRunning") { () -> Bool in self.voice?.running ?? false }
    Function("listen") { (opts: ListenOptions) in self.voice?.listen(opts) }
    Function("stopListening") { self.voice?.stopListening() }
    Function("speak") { (text: String, id: String) in self.voice?.speak(text, id: id) }
    Function("stopSpeaking") { self.voice?.stopSpeaking() }
    Function("tone") { (kind: String) in self.voice?.tone(kind) }
    Function("setNowPlaying") { (title: String, subtitle: String) in self.voice?.nowPlaying(title, subtitle) }

    // For the voice-vs-typed accuracy check: the same recogniser on a recorded question.
    AsyncFunction("transcribeFile") { (path: String, terms: [String], promise: Promise) in
      guard let rec = SFSpeechRecognizer(locale: Locale(identifier: "en-AU")), rec.isAvailable else {
        promise.reject("E_RECOGNIZER", "Speech recognition is not available"); return
      }
      let url = path.hasPrefix("file://") ? URL(string: path)! : URL(fileURLWithPath: path)
      let req = SFSpeechURLRecognitionRequest(url: url)
      req.contextualStrings = terms
      req.shouldReportPartialResults = false
      if #available(iOS 16, *) { req.addsPunctuation = true }
      var done = false
      _ = rec.recognitionTask(with: req) { result, error in
        if done { return }
        if let r = result, r.isFinal { done = true; promise.resolve(r.bestTranscription.formattedString) }
        else if let e = error { done = true; promise.reject("E_TRANSCRIBE", e.localizedDescription) }
      }
    }

    // The accuracy check's files live in the app's Documents folder (copied in by the simulator).
    Function("documentsPath") { () -> String in
      FileManager.default.urls(for: .documentDirectory, in: .userDomainMask)[0].path
    }
    AsyncFunction("readFile") { (path: String) throws -> String in try String(contentsOfFile: path, encoding: .utf8) }
    AsyncFunction("writeFile") { (path: String, text: String) throws in try text.write(toFile: path, atomically: true, encoding: .utf8) }

    OnDestroy { self.voice?.stop() }
  }
}

final class VoiceSession: NSObject {
  typealias Emit = (String, [String: Any]) -> Void
  private let emit: Emit
  private let q = DispatchQueue(label: "airpods-mode")
  private let engine = AVAudioEngine()
  private let player = AVAudioPlayerNode()
  private let synth = AVSpeechSynthesizer()
  private let speakFormat = AVAudioFormat(standardFormatWithSampleRate: 22050, channels: 1)!
  private var converters: [String: AVAudioConverter] = [:]
  private let recognizer = SFSpeechRecognizer(locale: Locale(identifier: "en-AU"))
  private(set) var running = false
  private var observers: [NSObjectProtocol] = []
  private var remoteTargets: [(MPRemoteCommand, Any)] = []

  // listening
  private var request: SFSpeechAudioBufferRecognitionRequest?
  private var task: SFSpeechRecognitionTask?
  private var opts = ListenOptions()
  private var heard = ""
  private var started = Date()
  private var changed = Date()
  private var turn = 0
  private var timer: DispatchSourceTimer?

  // speaking
  private var speakingId: String?
  private var speakingText = ""
  private var queued = 0
  private var written = false

  init(emit: @escaping Emit) {
    self.emit = emit
    super.init()
  }

  private func log(_ s: String) { emit("onLog", ["message": s]) }

  // -- session ----------------------------------------------------------------------------------

  func start() throws -> [String: Any] {
    if running { return info() }
    let s = AVAudioSession.sharedInstance()
    var options: AVAudioSession.CategoryOptions = [.allowBluetoothA2DP, .defaultToSpeaker]
    if #available(iOS 26.0, *) { options.insert(.allowBluetoothHFP) } else { options.insert(.allowBluetooth) }
    try s.setCategory(.playAndRecord, mode: .voiceChat, options: options)
    try s.setActive(true)

    // Voice processing (echo cancellation) on the engine's input; not on every device / the simulator.
    do { try engine.inputNode.setVoiceProcessingEnabled(true) } catch { log("voice processing off: \(error.localizedDescription)") }
    if #available(iOS 17.0, *) {
      engine.inputNode.voiceProcessingOtherAudioDuckingConfiguration = .init(enableAdvancedDucking: false, duckingLevel: .min)
    }
    engine.attach(player)
    engine.connect(player, to: engine.mainMixerNode, format: speakFormat)
    try installTapAndStart()
    running = true
    observe()
    remote(on: true)
    nowPlaying("AirPods mode", "Listening")
    return info()
  }

  private func installTapAndStart() throws {
    let input = engine.inputNode
    input.removeTap(onBus: 0)
    let format = input.outputFormat(forBus: 0)
    guard format.sampleRate > 0 else { throw NSError(domain: "AirpodsMode", code: 1, userInfo: [NSLocalizedDescriptionKey: "No microphone is available."]) }
    input.installTap(onBus: 0, bufferSize: 1024, format: format) { [weak self] buffer, _ in
      guard let self else { return }
      let mono = buffer.format.channelCount > 1 ? Self.firstChannel(buffer) : buffer
      self.q.async { self.request?.append(mono) }
    }
    engine.prepare()
    try engine.start()
    player.play()
  }

  /// Voice processing can hand the tap several channels; the recogniser wants one.
  private static func firstChannel(_ b: AVAudioPCMBuffer) -> AVAudioPCMBuffer {
    guard let f = AVAudioFormat(commonFormat: .pcmFormatFloat32, sampleRate: b.format.sampleRate, channels: 1, interleaved: false),
          let out = AVAudioPCMBuffer(pcmFormat: f, frameCapacity: b.frameLength),
          let src = b.floatChannelData, let dst = out.floatChannelData else { return b }
    out.frameLength = b.frameLength
    dst[0].update(from: src[0], count: Int(b.frameLength))
    return out
  }

  private func info() -> [String: Any] {
    let v = Self.bestVoice()
    let route = AVAudioSession.sharedInstance().currentRoute
    return ["voice": v?.name ?? "", "quality": v?.quality.rawValue ?? 0,
            "input": route.inputs.first?.portName ?? "", "output": route.outputs.first?.portName ?? "",
            "onDevice": recognizer?.supportsOnDeviceRecognition ?? false]
  }

  func stop() {
    guard running else { return }
    running = false
    q.sync { endTurn() }
    synth.stopSpeaking(at: .immediate)
    player.stop()
    engine.inputNode.removeTap(onBus: 0)
    engine.stop()
    observers.forEach { NotificationCenter.default.removeObserver($0) }
    observers = []
    remote(on: false)
    MPNowPlayingInfoCenter.default().nowPlayingInfo = nil
    try? AVAudioSession.sharedInstance().setActive(false, options: .notifyOthersOnDeactivation)
  }

  private func observe() {
    let nc = NotificationCenter.default
    let s = AVAudioSession.sharedInstance()
    observers.append(nc.addObserver(forName: AVAudioSession.interruptionNotification, object: s, queue: nil) { [weak self] n in
      guard let self, let raw = n.userInfo?[AVAudioSessionInterruptionTypeKey] as? UInt,
            let type = AVAudioSession.InterruptionType(rawValue: raw) else { return }
      if type == .began {
        self.emit("onInterrupt", ["state": "began"])
      } else {
        try? s.setActive(true)
        self.q.sync { self.restartEngine() }
        self.emit("onInterrupt", ["state": "ended"])
      }
    })
    observers.append(nc.addObserver(forName: AVAudioSession.routeChangeNotification, object: s, queue: nil) { [weak self] n in
      guard let self, let raw = n.userInfo?[AVAudioSessionRouteChangeReasonKey] as? UInt,
            let reason = AVAudioSession.RouteChangeReason(rawValue: raw) else { return }
      let out = s.currentRoute.outputs.first?.portName ?? ""
      if reason == .oldDeviceUnavailable { self.emit("onRoute", ["change": "lost", "output": out]) }
      else if reason == .newDeviceAvailable { self.emit("onRoute", ["change": "new", "output": out]) }
    })
    // A new route (AirPods in or out) stops the engine and can change the microphone's format.
    observers.append(nc.addObserver(forName: .AVAudioEngineConfigurationChange, object: engine, queue: nil) { [weak self] _ in
      guard let self else { return }
      self.q.async { self.restartEngine() }
    })
  }

  /// On `q`. The engine stopped (new route, call ended): start it again. A sentence that was being
  /// spoken lost its queued audio, so it is said again from the start rather than left hanging.
  private func restartEngine() {
    guard running else { return }
    let cut = speakingId.map { ($0, speakingText) }
    speakingId = nil            // the old buffers' callbacks no longer count
    synth.stopSpeaking(at: .immediate)
    player.stop()
    do {
      if engine.isRunning { engine.stop() }
      try installTapAndStart()
      log("audio restarted on \(AVAudioSession.sharedInstance().currentRoute.inputs.first?.portName ?? "?")")
      if let (id, text) = cut { startSpeaking(text, id: id) }
    } catch {
      if let (id, _) = cut { emit("onSpoken", ["id": id, "interrupted": true]) }
      emit("onError", ["message": "Audio could not restart: \(error.localizedDescription)"])
    }
  }

  // -- listening --------------------------------------------------------------------------------

  func listen(_ o: ListenOptions) {
    q.async { [self] in
      endTurn()
      guard running, let rec = recognizer, rec.isAvailable else {
        emit("onError", ["message": "Speech recognition is not available right now."]); return
      }
      opts = o
      turn += 1
      let mine = turn
      let req = SFSpeechAudioBufferRecognitionRequest()
      req.shouldReportPartialResults = true
      req.contextualStrings = o.terms
      req.taskHint = .dictation
      if #available(iOS 16, *) { req.addsPunctuation = true }
      if o.onDevice && rec.supportsOnDeviceRecognition { req.requiresOnDeviceRecognition = true }
      request = req
      heard = ""
      started = Date()
      changed = Date()
      task = rec.recognitionTask(with: req) { [weak self] result, error in
        guard let self else { return }
        self.q.async {
          guard mine == self.turn else { return }
          if let r = result {
            let text = r.bestTranscription.formattedString
            if text != self.heard {
              self.heard = text
              self.changed = Date()
              self.emit("onPartial", ["text": text, "mode": self.opts.mode])
            }
            if r.isFinal { self.finish(timedOut: false) }
          } else if error != nil {
            // "no speech" and the recogniser's own time limit: carry on listening in a new request
            if self.heard.isEmpty { self.restartRequest() } else { self.finish(timedOut: false) }
          }
        }
      }
      startTimer()
    }
  }

  private func restartRequest() {
    let o = opts
    let elapsed = Date().timeIntervalSince(started) * 1000
    if o.timeoutMs > 0 && elapsed >= o.timeoutMs { finish(timedOut: true); return }
    var next = o
    if o.timeoutMs > 0 { next.timeoutMs = o.timeoutMs - elapsed }
    q.async { self.listen(next) }
  }

  private func startTimer() {
    timer?.cancel()
    let t = DispatchSource.makeTimerSource(queue: q)
    t.schedule(deadline: .now() + 0.15, repeating: 0.15)
    t.setEventHandler { [weak self] in
      guard let self, self.request != nil else { return }
      let now = Date()
      if !self.heard.isEmpty && now.timeIntervalSince(self.changed) * 1000 >= self.opts.silenceMs {
        self.finish(timedOut: false)
      } else if self.heard.isEmpty && self.opts.timeoutMs > 0 && now.timeIntervalSince(self.started) * 1000 >= self.opts.timeoutMs {
        self.finish(timedOut: true)
      } else if self.heard.isEmpty && now.timeIntervalSince(self.started) > 50 {
        self.restartRequest()   // Apple's recognition requests run about a minute at most
      }
    }
    t.resume()
    timer = t
  }

  /// The turn is over: hand what was heard to JS and stop feeding the recogniser.
  private func finish(timedOut: Bool) {
    guard request != nil else { return }
    let text = heard.trimmingCharacters(in: .whitespacesAndNewlines)
    let mode = opts.mode
    endTurn()
    emit("onUtterance", ["text": text, "mode": mode, "timedOut": timedOut])
  }

  private func endTurn() {
    timer?.cancel(); timer = nil
    request?.endAudio(); request = nil
    task?.cancel(); task = nil
    turn += 1
  }

  func stopListening() { q.async { self.endTurn() } }

  // -- speaking ---------------------------------------------------------------------------------

  static func bestVoice() -> AVSpeechSynthesisVoice? {
    let pref = ["en-AU": 3, "en-GB": 2, "en-IE": 1, "en-US": 1]
    let voices = AVSpeechSynthesisVoice.speechVoices().filter { v in
      guard pref[v.language] != nil else { return false }
      if #available(iOS 17.0, *) { if v.voiceTraits.contains(.isNoveltyVoice) || v.voiceTraits.contains(.isPersonalVoice) { return false } }
      return true
    }
    return voices.max { a, b in
      (a.quality.rawValue * 10 + pref[a.language]!) < (b.quality.rawValue * 10 + pref[b.language]!)
    } ?? AVSpeechSynthesisVoice(language: "en-AU")
  }

  func speak(_ text: String, id: String) {
    q.async { [self] in
      guard running else { return }
      if speakingId != nil { interruptSpeech() }
      startSpeaking(text, id: id)
    }
  }

  /// On `q`. Writes the voice into the player; onSpoken follows when the last buffer has played.
  private func startSpeaking(_ text: String, id: String) {
    do {
      speakingId = id
      speakingText = text
      queued = 0
      written = false
      let u = AVSpeechUtterance(string: text)
      u.voice = Self.bestVoice()
      u.rate = AVSpeechUtteranceDefaultSpeechRate
      u.postUtteranceDelay = 0
      synth.write(u) { [weak self] buffer in
        guard let self else { return }
        self.q.async {
          guard self.speakingId == id else { return }
          guard let pcm = buffer as? AVAudioPCMBuffer, pcm.frameLength > 0 else {
            self.written = true
            self.checkSpoken(id)
            return
          }
          guard let out = self.convert(pcm) else { return }
          self.queued += 1
          self.player.scheduleBuffer(out, completionCallbackType: .dataPlayedBack) { [weak self] _ in
            self?.q.async {
              guard let self, self.speakingId == id else { return }
              self.queued -= 1
              self.checkSpoken(id)
            }
          }
        }
      }
    }
  }

  private func checkSpoken(_ id: String) {
    if written && queued <= 0 && speakingId == id {
      speakingId = nil
      emit("onSpoken", ["id": id, "interrupted": false])
    }
  }

  private func interruptSpeech() {
    let id = speakingId
    speakingId = nil
    synth.stopSpeaking(at: .immediate)
    player.stop()
    player.play()
    if let id { emit("onSpoken", ["id": id, "interrupted": true]) }
  }

  func stopSpeaking() { q.async { if self.speakingId != nil { self.interruptSpeech() } } }

  /// The voice's buffers (often 16-bit, 22 kHz) in the player's format.
  private func convert(_ b: AVAudioPCMBuffer) -> AVAudioPCMBuffer? {
    if b.format == speakFormat { return b }
    let key = "\(b.format.commonFormat.rawValue)-\(b.format.sampleRate)-\(b.format.channelCount)-\(b.format.isInterleaved)"
    if converters[key] == nil { converters[key] = AVAudioConverter(from: b.format, to: speakFormat) }
    guard let conv = converters[key] else { return nil }
    let cap = AVAudioFrameCount(Double(b.frameLength) * speakFormat.sampleRate / b.format.sampleRate) + 64
    guard let out = AVAudioPCMBuffer(pcmFormat: speakFormat, frameCapacity: cap) else { return nil }
    var given = false
    var err: NSError?
    conv.convert(to: out, error: &err) { _, status in
      if given { status.pointee = .noDataNow; return nil }
      given = true
      status.pointee = .haveData
      return b
    }
    return err == nil ? out : nil
  }

  // -- tones ------------------------------------------------------------------------------------

  func tone(_ kind: String) {
    q.async { [self] in
      guard running else { return }
      let notes: [(Double, Double)]
      switch kind {
      case "listen": notes = [(880, 0.07), (1320, 0.09)]      // rising: say your question
      case "heard": notes = [(988, 0.08)]                    // got it
      case "end": notes = [(1320, 0.07), (880, 0.07), (660, 0.12)]
      default: notes = [(740, 0.08)]
      }
      for (hz, secs) in notes { if let b = sine(hz, secs) { player.scheduleBuffer(b, completionHandler: nil) } }
    }
  }

  private func sine(_ hz: Double, _ secs: Double) -> AVAudioPCMBuffer? {
    let rate = speakFormat.sampleRate
    let n = AVAudioFrameCount(rate * secs)
    guard let b = AVAudioPCMBuffer(pcmFormat: speakFormat, frameCapacity: n), let d = b.floatChannelData else { return nil }
    b.frameLength = n
    let fade = Double(n) * 0.15
    for i in 0..<Int(n) {
      let env = min(1, Double(i) / fade, Double(Int(n) - i) / fade)
      d[0][i] = Float(sin(2 * .pi * hz * Double(i) / rate) * 0.22 * env)
    }
    return b
  }

  // -- lock screen and AirPods ------------------------------------------------------------------

  func nowPlaying(_ title: String, _ subtitle: String) {
    MPNowPlayingInfoCenter.default().nowPlayingInfo = [
      MPMediaItemPropertyTitle: title, MPMediaItemPropertyArtist: subtitle,
      MPMediaItemPropertyAlbumTitle: "Mechanic Assistant", MPNowPlayingInfoPropertyPlaybackRate: 1.0,
    ]
  }

  private func remote(on: Bool) {
    let rc = MPRemoteCommandCenter.shared()
    remoteTargets.forEach { cmd, target in cmd.removeTarget(target) }
    remoteTargets = []
    guard on else { return }
    let pairs: [(MPRemoteCommand, String)] = [
      (rc.togglePlayPauseCommand, "toggle"), (rc.playCommand, "toggle"), (rc.pauseCommand, "toggle"),
      (rc.nextTrackCommand, "next"), (rc.previousTrackCommand, "back"),
    ]
    for (cmd, name) in pairs {
      cmd.isEnabled = true
      let t = cmd.addTarget { [weak self] _ in self?.emit("onRemote", ["command": name]); return .success }
      remoteTargets.append((cmd, t))
    }
  }
}
