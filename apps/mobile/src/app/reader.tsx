// A manual page with the cited passage highlighted, and the pages around it to scroll through.
// It is the web app's own reader (index.html in embedded mode), so both apps show manuals the same way.
import { View } from 'react-native';
import { WebView } from 'react-native-webview';

import { Empty, Loading } from '@/components/ui';
import { settings } from '@/lib/api';
import { takeReader } from '@/lib/state';
import { c } from '@/lib/theme';

export default function Reader() {
  const req = takeReader();
  const { base, session, devPassword } = settings();
  // Handed to the page before it loads; it then calls the API with the same sign-in.
  const inject = `window.__READER__ = ${JSON.stringify({ ...req, token: session, password: devPassword })}; true;`;
  if (!req) return <Empty>Nothing to show.</Empty>;
  return (
    <View style={{ flex: 1, backgroundColor: c.paper }}>
      <WebView
        source={{ uri: base.replace(/\/+$/, '') + '/' }}
        injectedJavaScriptBeforeContentLoaded={inject}
        startInLoadingState
        renderLoading={() => <Loading />}
        originWhitelist={['https://*', 'http://*']}
        setSupportMultipleWindows={false}
        style={{ flex: 1, backgroundColor: c.paper }}
      />
    </View>
  );
}
