using System.Net.Http;
using System.Net.Http.Headers;
using System.Text;
using System.Text.Json;
using Microsoft.UI.Dispatching;
using Microsoft.UI.Xaml;
using Windows.UI.Notifications;
using Windows.UI.Notifications.Management;

namespace Kxko.DiscordNotificationBridge;

public sealed partial class MainWindow : Window
{
    private static readonly HttpClient Http = new() { Timeout = TimeSpan.FromSeconds(4) };
    private readonly DispatcherQueue _dispatcher;
    private readonly DispatcherQueueTimer _timer;
    private UserNotificationListener? _listener;
    private string? _token;
    private bool _busy;
    private bool _monitoring;
    private bool _subscribed;

    public MainWindow()
    {
        InitializeComponent();
        _dispatcher = DispatcherQueue.GetForCurrentThread();
        _timer = _dispatcher.CreateTimer();
        _timer.Interval = TimeSpan.FromSeconds(3);
        _timer.Tick += async (_, _) => await SyncDiscordNotificationsAsync();

        // Permission is persistent. Resume silently after sign-in only if the
        // user previously granted access and the local deck is configured.
        _listener = UserNotificationListener.Current;
        if (_listener.GetAccessStatus() == UserNotificationListenerAccessStatus.Allowed)
        {
            _token = ReadPairingToken();
            if (!string.IsNullOrWhiteSpace(_token))
            {
                StartMonitoring();
                StatusText.Text = "Permission already granted. Reconnecting to the local Kxko server…";
                _ = SyncDiscordNotificationsAsync();
            }
            else
            {
                StatusText.Text = "Windows permission is already granted. Install and pair the Kxko phone control server, then reopen this companion.";
            }
        }
    }

    private async void EnableButton_Click(object sender, RoutedEventArgs e)
    {
        EnableButton.IsEnabled = false;
        try
        {
            _token = ReadPairingToken();
            if (string.IsNullOrWhiteSpace(_token))
            {
                StatusText.Text = "Pair the phone control deck first. The pairing token was not found in %LOCALAPPDATA%\\KxkoControlDeck\\config.json.";
                return;
            }

            _listener ??= UserNotificationListener.Current;
            var access = await _listener.RequestAccessAsync();
            if (access != UserNotificationListenerAccessStatus.Allowed)
            {
                StatusText.Text = access == UserNotificationListenerAccessStatus.Denied
                    ? "Windows notification access was denied. You can change this permission in Windows Settings."
                    : "Windows permission was not granted. Select the button again to retry.";
                return;
            }

            StartMonitoring();
            StatusText.Text = "Windows permission granted. Forwarding only Discord notifications to this PC's local Kxko server.";
            await SyncDiscordNotificationsAsync();
        }
        catch (Exception ex)
        {
            StatusText.Text = "Could not start the notification bridge: " + ex.Message;
        }
        finally
        {
            EnableButton.IsEnabled = true;
        }
    }

    private void StartMonitoring()
    {
        if (_listener is null || string.IsNullOrWhiteSpace(_token)) return;
        _monitoring = true;
        if (!_subscribed)
        {
            _listener.NotificationChanged += Listener_NotificationChanged;
            _subscribed = true;
        }
        _timer.Start();
        StopButton.IsEnabled = true;
    }

    private void StopButton_Click(object sender, RoutedEventArgs e)
    {
        _monitoring = false;
        _timer.Stop();
        if (_listener is not null && _subscribed)
        {
            _listener.NotificationChanged -= Listener_NotificationChanged;
            _subscribed = false;
        }
        StopButton.IsEnabled = false;
        StatusText.Text = "Stopped. No notifications are being forwarded.";
    }

    private void Listener_NotificationChanged(UserNotificationListener sender, UserNotificationChangedEventArgs args)
    {
        if (!_monitoring) return;
        _dispatcher.TryEnqueue(async () => await SyncDiscordNotificationsAsync());
    }

    private static string? ReadPairingToken()
    {
        var path = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "KxkoControlDeck", "config.json");
        if (!File.Exists(path)) return null;
        using var document = JsonDocument.Parse(File.ReadAllText(path));
        return document.RootElement.TryGetProperty("pairing_token", out var value) ? value.GetString() : null;
    }

    private async Task SyncDiscordNotificationsAsync()
    {
        if (!_monitoring || _busy || _listener is null || string.IsNullOrEmpty(_token)) return;
        _busy = true;
        try
        {
            if (_listener.GetAccessStatus() != UserNotificationListenerAccessStatus.Allowed)
            {
                StopButton_Click(this, new RoutedEventArgs());
                StatusText.Text = "Windows notification permission is no longer available. Re-enable it in Windows Settings.";
                return;
            }

            var notifications = await _listener.GetNotificationsAsync(NotificationKinds.Toast);
            var items = new List<object>();
            var discordNotifications = notifications
                .Where(notification =>
                {
                    var appName = notification.AppInfo?.DisplayInfo?.DisplayName ?? string.Empty;
                    var appId = notification.AppInfo?.AppUserModelId ?? string.Empty;
                    return string.Equals(appName, "Discord", StringComparison.OrdinalIgnoreCase) ||
                        appId.Contains("Discord", StringComparison.OrdinalIgnoreCase);
                })
                .OrderByDescending(notification => notification.CreationTime)
                .Take(40);

            foreach (var notification in discordNotifications)
            {
                var binding = notification.Notification?.Visual?.GetBinding(KnownNotificationBindings.ToastGeneric);
                if (binding is null) continue;
                var text = binding.GetTextElements().Select(element => element.Text ?? string.Empty)
                    .Where(value => !string.IsNullOrWhiteSpace(value)).Take(8).ToList();
                if (text.Count == 0) continue;

                items.Add(new
                {
                    id = notification.Id.ToString(),
                    title = text[0],
                    body = string.Join("\n", text.Skip(1)),
                    created_at = notification.CreationTime.ToString("O")
                });
            }

            var payload = JsonSerializer.Serialize(new { items });
            using var request = new HttpRequestMessage(HttpMethod.Post, "http://127.0.0.1:8765/api/discord/notifications");
            request.Headers.Authorization = new AuthenticationHeaderValue("Bearer", _token);
            request.Content = new StringContent(payload, Encoding.UTF8, "application/json");
            using var response = await Http.SendAsync(request);
            response.EnsureSuccessStatusCode();
            StatusText.Text = $"Connected · {items.Count} Discord notification(s) currently available to Windows. Last sync: {DateTime.Now:T}.";
        }
        catch (Exception ex)
        {
            StatusText.Text = "Waiting for Kxko local server: " + ex.Message;
        }
        finally
        {
            _busy = false;
        }
    }
}