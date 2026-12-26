# Méthodes appelées par leur nom depuis Python ou JavaScript : ne pas les renommer.
-keep class fr.charles.garmin.MainActivity { public <methods>; }
-keep class fr.charles.garmin.Notifier { *; }
-keepclassmembers class * { @android.webkit.JavascriptInterface <methods>; }
