# Notes

Handy commands for this project. Run them from the `hire-relay` folder. Never put keys or passwords in this file, because the repo is public.

## Check OpenRouter usage

Shows what the key has used, its limit and what is left, in US dollars. It is free, because it does not call a model. The key is read from `.env` and never displayed.

```bash
uv run python -c "
import httpx2
from dotenv import dotenv_values
key = dotenv_values('.env')['OPENROUTER_API_KEY']
r = httpx2.get('https://openrouter.ai/api/v1/key', headers={'Authorization': f'Bearer {key}'})
d = r.json()['data']
print('used:', d['usage'], ' limit:', d['limit'], ' left:', d['limit_remaining'])
"
```

To see the cost of each request, open https://openrouter.ai/activity.
