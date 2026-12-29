from mandor.plugins.github.webhooks import GitHubWebhooks
from mandor.sdk import API_VERSION, Plugin

plugin = Plugin(api_version=API_VERSION, event_sources={"github": GitHubWebhooks})
