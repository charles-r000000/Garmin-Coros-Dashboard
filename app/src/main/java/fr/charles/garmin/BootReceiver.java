// Relance la veille après un redémarrage du téléphone ou une mise à jour.
package fr.charles.garmin;

import android.content.*;

public class BootReceiver extends BroadcastReceiver {
  @Override public void onReceive(Context c, Intent i) {
    AlarmReceiver.schedule(c);
  }
}
