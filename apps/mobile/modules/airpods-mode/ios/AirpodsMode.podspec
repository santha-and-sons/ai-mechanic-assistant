Pod::Spec.new do |s|
  s.name           = 'AirpodsMode'
  s.version        = '1.0.0'
  s.summary        = 'Hands-free voice session for Mechanic Assistant (AirPods mode)'
  s.description    = s.summary
  s.license        = 'UNLICENSED'
  s.author         = 'Mechanic Assistant'
  s.homepage       = 'https://github.com/santha-and-sons/ai-mechanic-assistant'
  s.platforms      = { :ios => '15.1' }
  s.swift_version  = '5.9'
  s.source         = { git: '' }
  s.static_framework = true
  s.dependency 'ExpoModulesCore'
  s.frameworks     = 'AVFoundation', 'Speech', 'MediaPlayer'
  s.pod_target_xcconfig = { 'DEFINES_MODULE' => 'YES', 'SWIFT_COMPILATION_MODE' => 'wholemodule' }
  s.source_files   = "**/*.{h,m,swift}"
end
