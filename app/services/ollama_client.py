"""
Ollama Client Service - Interface to local Ollama LLM

Handles all interactions with local Ollama instance for text generation.
Implements retry logic, timeout handling, and streaming support.
"""
import json
import logging
import requests
import time
from typing import Iterator, List, Dict, Optional

logger = logging.getLogger(__name__)


class OllamaClient:
    """Client for interacting with local Ollama instance"""
    
    def __init__(self, base_url: str = "http://localhost:11434", 
                 model: str = "llama3.2",
                 timeout: int = 60):
        """
        Initialize Ollama client.
        
        Args:
            base_url: Ollama API base URL
            model: Model name to use (llama3.2, mistral, etc.)
            timeout: Request timeout in seconds
        """
        self.base_url = base_url.rstrip('/')
        self.model = model
        self.timeout = timeout
        self.api_url = f"{self.base_url}/api"
        
        logger.info(f"Initialized OllamaClient: {self.model} at {self.base_url}")
    
    def is_available(self) -> bool:
        """
        Check if Ollama service is running and accessible.
        
        Returns:
            True if Ollama is available, False otherwise
        """
        try:
            response = requests.get(
                f"{self.base_url}/api/tags",
                timeout=5
            )
            available = response.status_code == 200
            
            if available:
                logger.info("Ollama service is available")
                # Check if our model is pulled
                models = response.json().get('models', [])
                model_names = [m.get('name', '') for m in models]
                if not any(self.model in name for name in model_names):
                    logger.warning(f"Model {self.model} not found. Available models: {model_names}")
            else:
                logger.warning(f"Ollama service returned status {response.status_code}")
                
            return available
            
        except requests.exceptions.RequestException as e:
            logger.error(f"Ollama service is not available: {e}")
            return False
    
    def generate(self, prompt: str, 
                 system_prompt: Optional[str] = None,
                 temperature: float = 0.7, 
                 max_tokens: int = 2000,
                 retry_count: int = 2) -> str:
        """
        Generate text using Ollama model.
        
        Args:
            prompt: User prompt
            system_prompt: Optional system prompt for context
            temperature: Sampling temperature (0.0 to 1.0)
            max_tokens: Maximum tokens to generate
            retry_count: Number of retries on failure
        
        Returns:
            Generated text
            
        Raises:
            OllamaError: If generation fails after retries
        """
        logger.info(f"Generating with {self.model}: {prompt[:100]}...")
        
        # Build request payload
        payload = {
            "model": self.model,
            "prompt": prompt,
            "stream": False,
            "options": {
                "temperature": temperature,
                "num_predict": max_tokens
            }
        }
        
        if system_prompt:
            payload["system"] = system_prompt
        
        # Retry loop
        for attempt in range(retry_count + 1):
            try:
                start_time = time.time()
                
                response = requests.post(
                    f"{self.api_url}/generate",
                    json=payload,
                    timeout=self.timeout
                )
                
                elapsed = time.time() - start_time
                
                if response.status_code != 200:
                    raise OllamaError(
                        f"Ollama returned status {response.status_code}: {response.text}"
                    )
                
                result = response.json()
                generated_text = result.get('response', '').strip()
                
                logger.info(f"Generated {len(generated_text)} chars in {elapsed:.1f}s")
                
                return generated_text
                
            except requests.exceptions.Timeout:
                logger.warning(f"Ollama request timeout (attempt {attempt + 1}/{retry_count + 1})")
                if attempt >= retry_count:
                    raise OllamaError(f"Request timed out after {self.timeout}s")
                time.sleep(2)  # Wait before retry
                
            except requests.exceptions.RequestException as e:
                logger.warning(f"Ollama request failed (attempt {attempt + 1}/{retry_count + 1}): {e}")
                if attempt >= retry_count:
                    raise OllamaError(f"Request failed: {e}")
                time.sleep(2)
                
            except Exception as e:
                logger.error(f"Unexpected error in generate: {e}")
                raise OllamaError(f"Unexpected error: {e}")
        
        raise OllamaError("Generation failed after all retries")
    
    def stream_generate(self, prompt: str,
                       system_prompt: Optional[str] = None,
                       temperature: float = 0.7) -> Iterator[str]:
        """
        Generate text with streaming (yields chunks as they're generated).
        
        Args:
            prompt: User prompt
            system_prompt: Optional system prompt
            temperature: Sampling temperature
            
        Yields:
            Text chunks as they're generated
            
        Raises:
            OllamaError: If streaming fails
        """
        logger.info(f"Streaming generation with {self.model}")
        
        payload = {
            "model": self.model,
            "prompt": prompt,
            "stream": True,
            "options": {
                "temperature": temperature
            }
        }
        
        if system_prompt:
            payload["system"] = system_prompt
        
        try:
            response = requests.post(
                f"{self.api_url}/generate",
                json=payload,
                stream=True,
                timeout=self.timeout
            )
            
            if response.status_code != 200:
                raise OllamaError(f"Ollama returned status {response.status_code}")
            
            for line in response.iter_lines():
                if line:
                    chunk_data = json.loads(line.decode('utf-8'))
                    if 'response' in chunk_data:
                        yield chunk_data['response']
                    
                    # Check if done
                    if chunk_data.get('done', False):
                        break
            
            logger.info("Streaming generation completed")
                        
        except requests.exceptions.RequestException as e:
            logger.error(f"Streaming failed: {e}")
            raise OllamaError(f"Streaming failed: {e}")
    
    def chat(self, messages: List[Dict[str, str]], 
             temperature: float = 0.7,
             max_tokens: int = 2000) -> str:
        """
        Multi-turn chat interface.
        
        Args:
            messages: List of message dicts with 'role' and 'content'
                     e.g., [{"role": "user", "content": "Hello"}]
            temperature: Sampling temperature
            max_tokens: Maximum tokens to generate
            
        Returns:
            Generated response
            
        Raises:
            OllamaError: If chat fails
        """
        logger.info(f"Chat with {len(messages)} messages")
        
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "options": {
                "temperature": temperature,
                "num_predict": max_tokens
            }
        }
        
        try:
            response = requests.post(
                f"{self.api_url}/chat",
                json=payload,
                timeout=self.timeout
            )
            
            if response.status_code != 200:
                raise OllamaError(f"Chat returned status {response.status_code}")
            
            result = response.json()
            message = result.get('message', {})
            content = message.get('content', '').strip()
            
            logger.info(f"Chat response: {len(content)} chars")
            
            return content
            
        except requests.exceptions.RequestException as e:
            logger.error(f"Chat failed: {e}")
            raise OllamaError(f"Chat failed: {e}")
    
    def pull_model(self, model_name: Optional[str] = None) -> bool:
        """
        Pull/download a model from Ollama library.
        
        Args:
            model_name: Model to pull (uses self.model if not specified)
            
        Returns:
            True if successful, False otherwise
        """
        model = model_name or self.model
        logger.info(f"Pulling model: {model}")
        
        try:
            response = requests.post(
                f"{self.api_url}/pull",
                json={"name": model},
                stream=True,
                timeout=600  # 10 minute timeout for downloading
            )
            
            if response.status_code != 200:
                logger.error(f"Pull failed with status {response.status_code}")
                return False
            
            # Stream progress
            for line in response.iter_lines():
                if line:
                    data = json.loads(line.decode('utf-8'))
                    status = data.get('status', '')
                    logger.info(f"Pull status: {status}")
            
            logger.info(f"Successfully pulled {model}")
            return True
            
        except Exception as e:
            logger.error(f"Failed to pull model: {e}")
            return False


class OllamaError(Exception):
    """Custom exception for Ollama-related errors"""
    pass


# Example usage
if __name__ == "__main__":
    # Setup logging
    logging.basicConfig(
        level=logging.INFO,
        format='[%(asctime)s] %(levelname)s: %(message)s'
    )
    
    # Initialize client
    client = OllamaClient(model="llama3.2")
    
    # Check availability
    if not client.is_available():
        print("❌ Ollama is not running. Start it with: ollama serve")
        exit(1)
    
    print("✅ Ollama is available\n")
    
    # Test generation
    prompt = """You are a helpful AI assistant. Write a brief introduction to AI in one paragraph."""
    
    print("🤖 Generating...")
    result = client.generate(prompt, temperature=0.7)
    print(f"\n📝 Result:\n{result}\n")
    
    # Test streaming
    print("🤖 Streaming generation...")
    for chunk in client.stream_generate(prompt, temperature=0.7):
        print(chunk, end='', flush=True)
    print("\n")
