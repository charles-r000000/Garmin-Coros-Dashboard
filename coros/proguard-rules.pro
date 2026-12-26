# Méthodes appelées par leur nom depuis Python ou JavaScript : ne pas les renommer.
-keep class fr.charles.coros.MainActivity { public <methods>; }
-keep class fr.charles.coros.Notifier { *; }
-keepclassmembers class * { @android.webkit.JavascriptInterface <methods>; }
