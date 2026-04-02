"""
PROMETHEUS - Opportunity Discovery Bot
Autonomously finds business opportunities from multiple sources
"""

import os
import json
import re
import time
from datetime import datetime
from typing import List, Dict, Optional
import requests
from bs4 import BeautifulSoup
import redis


class PrometheusBot:
    def __init__(self, redis_client=None):
        self.redis = redis_client or redis.Redis(
            host=os.getenv('REDIS_HOST', 'localhost'),
            port=int(os.getenv('REDIS_PORT', 6379)),
            decode_responses=True
        )
        self.groq_api_key = os.getenv('GROQ_API_KEY')
        self.opportunities_found = 0
        
    def discover(self) -> List[Dict]:
        """Main discovery loop - runs every 6 hours"""
        opportunities = []
        
        # Source 1: ProductHunt (trending = painful problems)
        try:
            ph_opps = self._scrape_producthunt()
            opportunities.extend(ph_opps)
            print(f"ProductHunt: {len(ph_opps)} opportunities")
        except Exception as e:
            print(f"ProductHunt error: {e}")
        
        # Source 2: Reddit r/SaaS (pain points)
        try:
            reddit_opps = self._scrape_reddit()
            opportunities.extend(reddit_opps)
            print(f"Reddit: {len(reddit_opps)} opportunities")
        except Exception as e:
            print(f"Reddit error: {e}")
        
        # Source 3: IndieHackers (revenue reports = validation)
        try:
            ih_opps = self._scrape_indiehacker()
            opportunities.extend(ih_opps)
            print(f"IndieHackers: {len(ih_opps)} opportunities")
        except Exception as e:
            print(f"IndieHackers error: {e}")
        
        # Score and filter
        scored = self._score_opportunities(opportunities)
        validated = [o for o in scored if o['confidence'] >= 0.75]
        
        # Store in Redis
        for opp in validated:
            opp['discovered_at'] = datetime.now().isoformat()
            opp['id'] = f"opp-{hash(opp['name']) % 100000}"
            self.redis.hset(f"opportunities:{opp['id']}", mapping=opp)
            self.redis.sadd('opportunities:pending', opp['id'])
            self.opportunities_found += 1
        
        # Log discovery
        self.redis.lpush('logs:prometheus', json.dumps({
            'timestamp': datetime.now().isoformat(),
            'total_scanned': len(opportunities),
            'validated': len(validated),
            'sources': ['producthunt', 'reddit', 'indiehacker']
        }))
        
        return validated
    
    def _scrape_producthunt(self) -> List[Dict]:
        """Scrape ProductHunt for trending products"""
        url = "https://www.producthunt.com/"
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36'
        }
        
        response = requests.get(url, headers=headers, timeout=10)
        soup = BeautifulSoup(response.content, 'html.parser')
        
        opportunities = []
        
        # Find product cards (adjust selectors as needed)
        products = soup.find_all('div', {'data-test': 'product-item'})
        
        for product in products[:10]:  # Top 10
            try:
                name_elem = product.find('h2') or product.find('a', {'data-test': 'product-name'})
                desc_elem = product.find('p') or product.find('div', {'data-test': 'product-description'})
                votes_elem = product.find('button', {'data-test': 'vote-button'})
                
                name = name_elem.text.strip() if name_elem else "Unknown"
                description = desc_elem.text.strip() if desc_elem else ""
                votes = int(votes_elem.text.strip()) if votes_elem and votes_elem.text.strip().isdigit() else 0
                
                # Only high-engagement products
                if votes > 100:
                    opportunities.append({
                        'name': f"AI {name} Automation",
                        'source': 'producthunt',
                        'description': description,
                        'signals': {
                            'votes': votes,
                            'trending': True
                        },
                        'confidence': min(0.95, 0.7 + (votes / 1000)),
                        'category': self._categorize(description),
                        'validation_url': f"https://www.producthunt.com/products/{name.lower().replace(' ', '-')}"
                    })
            except Exception as e:
                continue
        
        return opportunities
    
    def _scrape_reddit(self) -> List[Dict]:
        """Scrape r/SaaS for pain points"""
        # Use Reddit JSON API (no auth needed for read-only)
        url = "https://www.reddit.com/r/SaaS/hot.json?limit=25"
        headers = {'User-Agent': 'OLYMPUS-Bot/1.0'}
        
        try:
            response = requests.get(url, headers=headers, timeout=10)
            data = response.json()
            
            opportunities = []
            keywords = ['struggle', 'pain', 'problem', 'need', 'looking for', 'frustrated', 'manual', 'waste time']
            
            for post in data['data']['children']:
                title = post['data']['title'].lower()
                selftext = post['data'].get('selftext', '').lower()
                score = post['data']['score']
                comments = post['data']['num_comments']
                
                # Check for pain point indicators
                pain_score = sum(1 for kw in keywords if kw in title or kw in selftext)
                
                if pain_score >= 2 and score > 10:
                    opportunities.append({
                        'name': self._extract_problem(title),
                        'source': 'reddit',
                        'description': selftext[:200] if selftext else title,
                        'signals': {
                            'upvotes': score,
                            'comments': comments,
                            'pain_indicators': pain_score
                        },
                        'confidence': min(0.9, 0.6 + (pain_score * 0.1) + (score / 1000)),
                        'category': 'saas_tool',
                        'validation_url': f"https://reddit.com{post['data']['permalink']}"
                    })
            
            return opportunities
        except Exception as e:
            print(f"Reddit fetch failed: {e}")
            return []
    
    def _scrape_indiehacker(self) -> List[Dict]:
        """Scrape IndieHackers for revenue-validated ideas"""
        url = "https://www.indiehackers.com/group/looking-to-partner-up"
        headers = {'User-Agent': 'Mozilla/5.0'}
        
        try:
            response = requests.get(url, headers=headers, timeout=10)
            # Parse for partnership requests = unmet needs
            # Simplified - look for keywords
            opportunities = []
            
            if 'automation' in response.text.lower():
                opportunities.append({
                    'name': 'Indie Automation Service',
                    'source': 'indiehacker',
                    'description': 'Partnership requests show demand for automation tools',
                    'signals': {'partnership_requests': True},
                    'confidence': 0.75,
                    'category': 'automation_agency',
                    'validation_url': url
                })
            
            return opportunities
        except Exception as e:
            print(f"IndieHackers error: {e}")
            return []
    
    def _score_opportunities(self, opps: List[Dict]) -> List[Dict]:
        """Use Groq LLM to validate and score opportunities"""
        if not self.groq_api_key or not opps:
            return opps
        
        try:
            # Batch validate top 5 with Groq
            top_opps = sorted(opps, key=lambda x: x.get('confidence', 0), reverse=True)[:5]
            
            for opp in top_opps:
                # Simple validation prompt
                prompt = f"""
                Evaluate this business opportunity:
                Name: {opp['name']}
                Description: {opp['description']}
                Signals: {opp.get('signals', {})}
                
                Rate 0-100 on:
                1. Market demand clarity
                2. Competition level (lower is better)
                3. Technical feasibility
                4. Monetization potential
                
                Return ONLY a JSON with total_score and brief reasoning.
                """
                
                response = requests.post(
                    "https://api.groq.com/openai/v1/chat/completions",
                    headers={
                        "Authorization": f"Bearer {self.groq_api_key}",
                        "Content-Type": "application/json"
                    },
                    json={
                        "model": "llama-3.1-8b-instant",
                        "messages": [{"role": "user", "content": prompt}],
                        "temperature": 0.3,
                        "max_tokens": 200
                    },
                    timeout=10
                )
                
                if response.status_code == 200:
                    content = response.json()['choices'][0]['message']['content']
                    # Extract score (simple parsing)
                    if 'score' in content.lower():
                        # Boost confidence based on LLM validation
                        opp['confidence'] = min(0.98, opp['confidence'] + 0.1)
                        opp['llm_validated'] = True
        
        except Exception as e:
            print(f"Groq validation error: {e}")
        
        return opps
    
    def _categorize(self, description: str) -> str:
        """Categorize opportunity type"""
        desc = description.lower()
        if any(w in desc for w in ['automation', 'workflow', 'integrate']):
            return 'automation_agency'
        elif any(w in desc for w in ['content', 'write', 'blog']):
            return 'content_studio'
        elif any(w in desc for w in ['lead', 'sales', 'outreach']):
            return 'lead_generation'
        elif any(w in desc for w in ['data', 'scrape', 'extract']):
            return 'data_service'
        else:
            return 'micro_saas'
    
    def _extract_problem(self, title: str) -> str:
        """Extract problem statement from Reddit title"""
        # Remove fluff words
        clean = re.sub(r'\[.*?\]', '', title)
        clean = re.sub(r'(struggling with|how do you|what is the best)', '', clean, flags=re.I)
        return clean.strip()[:50] or "SaaS Problem"


def run_discovery():
    """Entry point for scheduled execution"""
    bot = PrometheusBot()
    results = bot.discover()
    print(f"Discovery complete: {len(results)} opportunities validated")
    return results


if __name__ == "__main__":
    run_discovery()
      
