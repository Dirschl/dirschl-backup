#include <stddef.h>
#include <stdint.h>

int argon2id_hash_raw(uint32_t time_cost, uint32_t memory_cost, uint32_t parallelism,
                      const void *password, size_t password_length,
                      const void *salt, size_t salt_length, void *hash, size_t hash_length);
